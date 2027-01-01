"""How a run ended, and what that allows the user to do next."""

from __future__ import annotations

import errno
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import get_args
from unittest.mock import Mock

import pytest
from pydantic import BaseModel, ValidationError

from ethernity.app.desk.execution.endings import RunStory, StoryAct, StoryButton, StoryStep
from ethernity.app.desk.execution.outcome import (
    EndingKind,
    RunEnding,
    RunFailure,
    SaveCheck,
    SavedState,
    SaveWatch,
    SuccessKind,
    ended_well,
    ending_from_error,
    ending_from_result,
    ending_from_stop,
    error_words,
    key_test_failed,
)
from ethernity.app.desk.execution.progress import KeyTest, RunProgress
from ethernity.app.desk.shown_text import shown_text
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.issues import JobIssue, JobValidationError
from ethernity.render.errors import RenderValidationError
from ethernity.security import DisposableWorkerError
from tests.support.runs import button_actions

SECRET = "correct horse battery staple"
READING = RunProgress(stages=("Read files", "Save"), stage_index=0)
MAKING = RunProgress(
    stages=("Read files", "Create and check PDFs", "Save"),
    stage_index=1,
    document="guide",
    pdfs=6,
)
SAVING = RunProgress(
    stages=("Read files", "Save"),
    stage_index=1,
    can_stop=False,
)
REDUCED = JobIssue(code="BACKUP_QR_CHUNK_SIZE_REDUCED", message="Smaller.", severity="warning")


@dataclass
class Stories:
    """Offers every way to run again, always. ``run_ending`` has to know when that is wrong."""

    failures: list[RunFailure] = field(default_factory=list)
    marked: tuple[Path, ...] = (Path("/a"),)
    folder: Path = Path("/out/backup-1")
    reports_pdfs: bool = True
    error: str = ""

    def done(
        self, kind: SuccessKind, result: AddFilesExecutionResult, progress: RunProgress
    ) -> RunStory:
        return replace(self._story(kind, "try_again"), error=self.error)

    def stopped(self, progress: RunProgress) -> RunStory:
        return self._story("stopped", "go_back")

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        self.failures.append(failure)
        return self._story("failed", "try_again")

    def _story(self, title: str, first: StoryAct) -> RunStory:
        acts: tuple[StoryAct, ...] = ("try_again", "start_again", "go_back")
        return RunStory(
            title=title,
            sentence="",
            steps=(
                StoryStep("Read files", state="done"),
                *(StoryStep(act, act=act) for act in acts),
            ),
            buttons=tuple(StoryButton(act, act) for act in acts),
            focus=first,
        )


@pytest.fixture
def stories() -> Stories:
    return Stories()


def succeeded(
    *pages: int | None, partial: bool = False, left: int | None = None
) -> AddFilesExecutionResult:
    documents = tuple(
        CreatedDocument(Path(f"backup-1/{number}.pdf"), "sheet", count)
        for number, count in enumerate(pages)
    )
    return Mock(
        spec=AddFilesExecutionResult,
        documents=documents[:left],
        output_paths=tuple(document.path for document in documents),
        partial=partial,
    )


def steps(ending: RunEnding) -> list[str]:
    return [step.text for step in ending.story.steps]


def failed(
    stories: Stories, error: Exception, progress: RunProgress, saved: SavedState = "nothing"
) -> RunEnding:
    return ending_from_error(
        error, progress=progress, saved=saved, stories=stories, secrets=(SECRET, None, "")
    )


@pytest.mark.parametrize(
    ("warnings", "kind"),
    [
        pytest.param((), "done", id="no notice"),
        pytest.param((REDUCED,), "done_with_notes", id="warning"),
        pytest.param((REDUCED.model_copy(update={"severity": "info"}),), "done", id="info"),
    ],
)
def test_a_saved_backup_reports_warnings_and_never_offers_a_second_run(
    stories: Stories, warnings: tuple[JobIssue, ...], kind: SuccessKind
) -> None:
    result = succeeded(2, 1)
    progress = replace(SAVING, warnings=warnings)

    ending = ending_from_result(result, progress=progress, saved="there", stories=stories)

    assert (ending.kind, ending.result, ending.detail) == (kind, result, None)
    assert button_actions(ending.story) == ["go_back"]
    assert steps(ending) == ["Read files", "go_back"]
    assert ending.story.first_button == "go_back"


def test_success_without_page_counts(stories: Stories) -> None:
    ending = ending_from_result(succeeded(2, None), progress=SAVING, saved="there", stories=stories)

    assert ending.kind == "done_uncounted"


def half_done(stories: Stories, words: str, secret: str = SECRET) -> RunEnding:
    """A run that saved its update, while ``words`` say why the new sheets were not made."""

    result = succeeded(2, partial=True)
    stories.error = words
    return ending_from_result(
        result, progress=SAVING, saved="there", stories=stories, secrets=(secret, None)
    )


def test_the_error_of_the_part_that_failed_can_be_shown(stories: Stories) -> None:
    ending = half_done(stories, "Not created: the disk\x1b is full\nsheet 2")

    assert ending.kind == "partly_done"
    assert ending.detail == "Not created: the disk\ufffd is full\nsheet 2"
    assert ending.story.error == ""


@pytest.mark.parametrize(
    ("left", "kind"), [(2, "done_uncounted"), (1, "partly_done"), (0, "save_unknown")]
)
def test_existing_pdfs_are_evidence_of_an_uncertain_save(
    stories: Stories, left: int, kind: EndingKind
) -> None:
    result = succeeded(None, None, left=left)
    ending = ending_from_result(result, progress=SAVING, saved="unknown", stories=stories)
    assert ending.kind == kind
    assert ending.saved == ("there" if left else "unknown")
    assert button_actions(ending.story) == ["go_back"]


def test_a_task_that_does_not_report_pdfs_misses_none(stories: Stories) -> None:
    stories.reports_pdfs = False

    ending = ending_from_result(
        succeeded(None, None, left=0), progress=SAVING, saved="unknown", stories=stories
    )

    assert ending.kind == "done"


@pytest.mark.parametrize(
    ("left", "partial", "reports_pdfs"),
    [
        pytest.param(2, False, True, id="every PDF was seen"),
        pytest.param(2, True, True, id="only a part was made"),
        pytest.param(0, False, False, id="the task reports no PDFs"),
    ],
)
def test_a_success_that_left_nothing_is_no_success(
    stories: Stories, left: int, partial: bool, reports_pdfs: bool
) -> None:
    stories.reports_pdfs = reports_pdfs
    result = succeeded(None, None, left=left, partial=partial)

    ending = ending_from_result(result, progress=SAVING, saved="nothing", stories=stories)

    assert (ending.kind, ending.saved) == ("saved_not_found", "unknown")
    assert button_actions(ending.story) == ["go_back"]


def test_stopped(stories: Stories) -> None:
    ending = ending_from_stop(progress=MAKING.as_stopping(), stories=stories)

    assert (ending.kind, ending.saved, ending.result) == ("stopped", "nothing", None)
    assert button_actions(ending.story) == ["try_again", "start_again", "go_back"]
    assert ending.story.first_button == "go_back"
    assert not ending.story.risky
    assert steps(ending) == ["Read files", "try_again", "start_again", "go_back"]


def test_failed_before_saving_saved_nothing_whatever_is_there(stories: Stories) -> None:
    ending = failed(stories, ValueError("no"), MAKING, "there")

    assert (ending.kind, ending.saved) == ("failed_before_saving", "nothing")
    assert "try_again" in button_actions(ending.story)
    assert ending.detail == "ValueError: no"
    assert not key_test_failed(ending, MAKING)


def test_failed_while_saving_and_nothing_is_there(stories: Stories) -> None:
    progress = replace(SAVING, testing=True, test=KeyTest())
    ending = failed(stories, OSError(errno.EIO, "io"), progress, "nothing")
    assert not key_test_failed(ending, progress)

    assert (ending.kind, ending.saved) == ("failed_while_saving", "nothing")
    assert "try_again" in button_actions(ending.story)


@pytest.mark.parametrize(
    ("saved", "kind"), [("there", "saved_not_confirmed"), ("unknown", "save_unknown")]
)
def test_no_second_run_when_the_first_may_have_been_saved(
    stories: Stories, saved: SavedState, kind: EndingKind
) -> None:
    progress = replace(SAVING, testing=True, test=KeyTest())
    ending = failed(stories, OSError(errno.EIO, "io"), progress, saved)
    assert not key_test_failed(ending, progress)

    assert (ending.kind, ending.saved) == (kind, saved)
    assert button_actions(ending.story) == ["go_back"]
    assert steps(ending) == ["Read files", "go_back"]
    assert ending.story.first_button == "go_back"
    assert stories.failures[0].saved == saved


def test_the_run_ended_without_an_answer(stories: Stories) -> None:
    result = {"status": "succeeded"}

    ending = ending_from_result(result, progress=SAVING, saved="unknown", stories=stories)

    assert (ending.kind, ending.result, ending.saved) == ("no_usable_result", None, "unknown")
    assert stories.failures[0].code == "RUNTIME_ERROR"
    assert ending.detail
    assert button_actions(ending.story) == ["go_back"]


def test_an_error_without_words_still_has_a_name(stories: Stories) -> None:
    ending = failed(stories, RuntimeError(), MAKING)

    assert (ending.kind, ending.detail) == ("no_usable_result", "RuntimeError")


def test_a_job_error_keeps_its_code_after_saving(stories: Stories) -> None:
    ending = failed(stories, CommandError(code="NOT_FOUND", message="It broke."), SAVING, "there")
    assert ending.kind == "saved_not_confirmed"
    assert ending.detail and "It broke." in ending.detail
    assert stories.failures[0].code == "NOT_FOUND"


def test_a_run_that_finished_after_all_is_a_success_even_when_a_stop_was_asked(
    stories: Stories,
) -> None:
    ending = ending_from_result(
        succeeded(1), progress=MAKING.as_stopping(), saved="there", stories=stories
    )

    assert ending.kind == "done"


def test_an_error_after_a_stop_was_asked_saved_nothing(stories: Stories) -> None:
    ending = failed(stories, ValueError("no"), MAKING.as_stopping(), "unknown")

    assert ending.saved == "nothing"


# What went wrong


def caused(error: Exception, cause: Exception) -> Exception:
    error.__cause__ = cause
    return error


def wrapped(cause: OSError) -> Exception:
    return caused(PermissionError(f"unable to read input file: {cause.filename}"), cause)


@pytest.mark.parametrize(
    ("error", "progress", "reason"),
    [
        (wrapped(PermissionError(errno.EACCES, "no", "/a/b")), READING, "file_refused"),
        (FileNotFoundError(errno.ENOENT, "no", "/a/b"), READING, "file_missing"),
        (OSError(errno.EIO, "io", "/a/b"), READING, "file_unreadable"),
        (caused(OSError("can't read"), OSError(errno.EIO, "io")), READING, "file_unreadable"),
        (OSError(errno.ENOSPC, "full"), MAKING, "disk_full"),
        (PermissionError(errno.EACCES, "no", "/out/.staging"), MAKING, "place_refused"),
        (OSError(errno.EROFS, "read-only", "/out/.staging"), MAKING, "place_refused"),
        (FileNotFoundError(errno.ENOENT, "no", "/out/.staging"), SAVING, "place_gone"),
        (OSError(errno.EIO, "io"), SAVING, "place_gone"),
        (OSError(errno.ENXIO, "gone"), MAKING, "place_gone"),
        (RenderValidationError("layout"), MAKING, "document_unreadable"),
        (ValueError("anything"), MAKING, "other"),
    ],
)
def test_the_reason_comes_from_the_error_and_the_stage(
    stories: Stories, error: Exception, progress: RunProgress, reason: str
) -> None:
    failed(stories, error, progress)

    (failure,) = stories.failures
    assert failure.reason == reason


REFUSED, GONE, BROKEN = errno.EACCES, errno.ENOENT, errno.EIO


@pytest.mark.parametrize(
    ("progress", "number", "path", "reason"),
    [
        # The save folder is looked at before anything is read.
        (READING, REFUSED, "/home/ada/paper", "place_refused"),
        (READING, GONE, "/home/ada/paper", "place_gone"),
        (READING, BROKEN, "/home/ada/paper", "place_gone"),
        (MAKING, REFUSED, "/home/ada", "place_refused"),
        (MAKING, REFUSED, "/home/ada/paper/.staging-1/guide.pdf", "place_refused"),
        (MAKING, REFUSED, "/home/ada/paper/backup-1", "place_refused"),
        (SAVING, GONE, "/home/ada/paper/backup-1/guide.pdf", "place_gone"),
        # The kit and an update make their hidden folder in the first stage.
        (READING, REFUSED, "/home/ada/paper/.kit-1", "place_refused"),
        # What was marked.
        (READING, REFUSED, "/home/ada/legal", "file_refused"),
        (READING, GONE, "/home/ada/legal/old/trust.pdf", "file_missing"),
        (READING, GONE, "/home/ada/paper/list.txt", "file_missing"),
        # Something else: the settings, a font, a temporary file.
        (READING, GONE, "/home/ada/paper/settings.toml", "other"),
        (READING, REFUSED, "/home/ada/.config/settings.toml", "other"),
        (READING, BROKEN, "/home/ada/.config/settings.toml", "other"),
        (READING, GONE, "/home/ada/legal-old/trust.pdf", "other"),
        (MAKING, GONE, "/app/fonts/sans.ttf", "other"),
        (MAKING, GONE, "/home/ada/paper/app/fonts/sans.ttf", "other"),
        (SAVING, GONE, "/home/ada/paper/app/fonts/sans.ttf", "other"),
    ],
)
def test_only_the_place_that_the_error_names_is_blamed(
    progress: RunProgress, number: int, path: str, reason: str
) -> None:
    stories = Stories(
        marked=(Path("/home/ada/legal"), Path("/home/ada/paper/list.txt")),
        folder=Path("/home/ada/paper/backup-<id>"),
    )
    if progress is SAVING:
        # By now the core has told the real name.
        progress = replace(progress, folder=Path("/home/ada/paper/backup-1"))

    failed(stories, OSError(number, "no", path), progress)

    (failure,) = stories.failures
    assert failure.reason == reason
    assert failure.path == (None if reason == "other" else Path(path))


@pytest.mark.parametrize(
    ("progress", "path", "reason"),
    [
        (READING, "/legal/paper", "place_refused"),
        (MAKING, "/legal/paper/.staging-1", "place_refused"),
        (READING, "/legal/paper/trust.pdf", "file_refused"),
        (READING, "/legal", "file_refused"),
    ],
)
def test_saving_inside_a_marked_folder(progress: RunProgress, path: str, reason: str) -> None:
    stories = Stories(marked=(Path("/legal"),), folder=Path("/legal/paper/backup-1"))

    failed(stories, PermissionError(errno.EACCES, "no", path), progress)

    assert stories.failures[0].reason == reason


@pytest.mark.parametrize(
    ("progress", "reason"), [(READING, "file_refused"), (MAKING, "place_refused")]
)
def test_saving_in_the_marked_folder_itself(progress: RunProgress, reason: str) -> None:
    stories = Stories(marked=(Path("/legal"),), folder=Path("/legal/backup-1"))

    failed(stories, PermissionError(errno.EACCES, "no", "/legal"), progress)

    assert stories.failures[0].reason == reason


def test_the_settings_are_not_the_save_folder_when_saving_at_home(stories: Stories) -> None:
    stories.folder = Path("/home/ada/backup-1")

    failed(
        stories,
        PermissionError(errno.EACCES, "no", "/home/ada/.config/ethernity/config.toml"),
        READING,
    )

    assert stories.failures[0].reason == "other"


def test_a_place_is_known_behind_a_link(tmp_path: Path) -> None:
    (tmp_path / "real" / "legal").mkdir(parents=True)
    (tmp_path / "real" / "paper").mkdir()
    try:
        (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    except (NotImplementedError, OSError) as error:
        pytest.skip(f"links are unavailable: {error}")
    by_link = Stories(
        marked=(tmp_path / "link" / "legal",), folder=tmp_path / "link" / "paper" / "backup-1"
    )
    real = Stories(
        marked=(tmp_path / "real" / "legal",), folder=tmp_path / "real" / "paper" / "backup-1"
    )

    for stories, top in ((by_link, "real"), (real, "link"), (by_link, "link")):
        for name, progress in (("legal/will.pdf", READING), ("paper/.staging-1", MAKING)):
            error = PermissionError(errno.EACCES, "no", str(tmp_path / top / name))
            failed(stories, error, progress)

    expected = ["file_refused", "place_refused"]
    assert [failure.reason for failure in by_link.failures] == expected * 2
    assert [failure.reason for failure in real.failures] == expected


def test_a_path_that_no_disk_can_have_is_no_new_error(stories: Stories) -> None:
    ending = failed(stories, FileNotFoundError(errno.ENOENT, "no", "/a/\0"), READING)

    assert ending.kind == "failed_before_saving"


@pytest.mark.parametrize(
    ("progress", "number"),
    [
        pytest.param(READING, errno.EMFILE, id="read-EMFILE"),
        pytest.param(MAKING, errno.EMFILE, id="make-EMFILE"),
        pytest.param(SAVING, errno.EMFILE, id="save-EMFILE"),
        pytest.param(MAKING, errno.EEXIST, id="existing file"),
        pytest.param(MAKING, errno.ECONNRESET, id="connection reset"),
        pytest.param(MAKING, errno.EAGAIN, id="try-again"),
        pytest.param(MAKING, errno.EPIPE, id="broken-pipe"),
        pytest.param(MAKING, errno.ENOMEM, id="out-of-memory"),
        pytest.param(MAKING, errno.ELOOP, id="symlink-loop"),
        pytest.param(MAKING, errno.EINVAL, id="invalid-argument"),
    ],
)
def test_an_error_that_is_not_about_the_drive_does_not_blame_it(
    stories: Stories, progress: RunProgress, number: int
) -> None:
    failed(stories, OSError(number, "no", "/a/b"), progress)
    failed(stories, caused(ValueError("in use"), OSError(number, "no")), progress)

    assert [failure.reason for failure in stories.failures] == ["other", "other"]


@pytest.mark.parametrize(
    ("progress", "number"),
    [
        pytest.param(READING, errno.EACCES, id="read-EACCES"),
        pytest.param(MAKING, errno.EACCES, id="make-EACCES"),
        pytest.param(MAKING, errno.EPERM, id="make-EPERM"),
        pytest.param(MAKING, errno.ENOENT, id="make-ENOENT"),
        pytest.param(MAKING, None, id="make-no number"),
    ],
)
def test_a_refusal_that_names_no_path_blames_nothing(
    stories: Stories, progress: RunProgress, number: int | None
) -> None:
    error = FileNotFoundError("no") if number is None else OSError(number, "no")

    failed(stories, error, progress)

    assert stories.failures[0].reason == "other"


def test_the_first_number_decides(stories: Stories) -> None:
    error = caused(OSError(errno.EMFILE, "no"), OSError(errno.ENOSPC, "full"))

    failed(stories, error, MAKING)

    assert stories.failures[0].reason == "other"


CHECK_FAILED = "PDF appearance validation worker failed: rendered guide has invisible text"


@pytest.mark.parametrize(
    ("worker", "reason"),
    [
        (DisposableWorkerError(CHECK_FAILED), "document_unreadable"),
        (OSError(errno.EAGAIN, "no"), "other"),
        (OSError(errno.ENOSPC, "full"), "disk_full"),
        (RuntimeError("can't start new thread"), "other"),
    ],
)
def test_a_pdf_is_only_unreadable_when_it_was_looked_at(
    stories: Stories, worker: Exception, reason: str
) -> None:
    if not isinstance(worker, DisposableWorkerError):
        worker = caused(DisposableWorkerError("worker could not start"), worker)

    failed(stories, caused(RenderValidationError(str(worker)), worker), MAKING)

    assert stories.failures[0].reason == reason


def test_a_failure_says_where_it_happened(stories: Stories) -> None:
    failed(stories, wrapped(PermissionError(errno.EACCES, "no", "/a/b.pdf")), READING)
    failed(stories, RenderValidationError("layout"), MAKING)

    file, document = stories.failures
    assert (file.stage, file.path) == ("Read files", Path("/a/b.pdf"))
    assert (document.stage, document.document) == ("Create and check PDFs", "guide")


def test_a_refused_choice_keeps_its_own_words(stories: Stories) -> None:
    issue = JobIssue(code="BACKUP_FILES_REQUIRED", message="Choose files.", section="files")
    error = JobValidationError(issue)

    failed(stories, error, READING)

    assert error.section == "files"
    (failure,) = stories.failures
    assert (failure.reason, failure.message) == ("not_ready", "Choose files.")
    assert failure.code == "BACKUP_FILES_REQUIRED"


# Whether the task is over


@pytest.mark.parametrize(
    ("saved", "acts", "over"),
    [
        ("there", ("open_pdfs",), True),
        ("there", ("open_folder", "go_back"), False),
        ("nothing", ("try_again",), False),
    ],
)
def test_a_task_is_over_once_it_saved_and_offers_no_way_back(
    saved: SavedState, acts: tuple[StoryAct, ...], over: bool
) -> None:
    buttons = tuple(StoryButton(act, act) for act in acts)
    story = RunStory(title="", sentence="", buttons=buttons)

    assert RunEnding(kind="done", story=story, saved=saved).task_is_over is over


# Nothing secret is shown


class Typed(BaseModel):
    words: int


def pydantic_error() -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        Typed(words=SECRET)
    return caught.value


@pytest.mark.parametrize("source", ["typed", "cause", "hidden", "value only", "copied"])
def test_what_was_typed_is_never_in_the_error(stories: Stories, source: str) -> None:
    error = pydantic_error()
    outer = RuntimeError(f"not valid: {error}")
    if source == "cause":
        outer.__cause__ = error
    elif source in {"hidden", "value only"}:
        if source == "value only":
            outer = RuntimeError(f"can't use {SECRET}")
        outer.__context__ = error
        outer.__suppress_context__ = True
    failure = error if source == "typed" else outer
    assert error_words(failure, ()) is None
    ending = ending_from_error(failure, progress=MAKING, saved="nothing", stories=stories)

    assert ending.detail
    assert SECRET not in ending.detail
    assert SECRET not in repr(ending)
    assert SECRET not in repr(stories.failures)


def spellings(secret: str) -> set[str]:
    """Distinct spellings a validation error, terminal, or outer exception can expose."""
    return {
        secret,
        repr(secret),
        ascii(secret),
        shown_text(secret),
        "".join(char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in secret),
        " ".join(secret.split()),
        f"'{secret}'",
        repr(f'"{secret}"'),
    }


@pytest.mark.parametrize(
    "secret",
    [
        SECRET,
        "correct\u3000horse\u3000battery",
        "correct\u00a0horse battery",
        "correct\thorse\tbattery",
        "correct horse\u200bbattery",
        "correct  horse battery ",
        "na\u00efve \u5bb6 horse",
        "na\u00efve\u3000horse",
        "correct\u3000horse\tna\u00efve",
        "horse's battery",
        "correct\nhorse\x1bbattery",
        'horse\'s "battery"',
        "horse\\battery",
        "horse\\",
    ],
    ids=ascii,
)
def test_the_words_of_an_error_never_repeat_the_passphrase(secret: str) -> None:
    for spelling in spellings(secret):
        assert error_words(ValueError(f"wrong: {spelling} was typed"), (None, secret)) is None


@pytest.mark.parametrize(
    "error",
    [
        ValueError,
        lambda text: JobValidationError(JobIssue(code="X", message=text)),
        lambda text: CommandError(code="NOT_FOUND", message=text),
        None,
    ],
    ids=["raised", "refused", "reported", "half done"],
)
def test_a_passphrase_that_is_known_is_never_in_the_ending(
    stories: Stories, error: Callable[[str], Exception] | None
) -> None:
    secret = "correct\nhorse\x1bbattery"
    for spelling in spellings(secret):
        words = f"wrong: {spelling} was typed"
        if error is None:
            ending = half_done(stories, words, secret)
            assert ending.kind == "partly_done"
        else:
            ending = ending_from_error(
                error(words), progress=MAKING, saved="nothing", stories=stories, secrets=(secret,)
            )
            assert ending.kind == "failed_before_saving"
        assert ending.detail
        assert "horse" not in ending.detail
        assert "was typed" in ending.detail.splitlines()[-1]
        assert "horse" not in ending.story.error
        assert "horse" not in repr(ending)
        assert "horse" not in repr(stories.failures)


def test_the_words_of_an_error_are_shown_when_they_hold_nothing_that_was_typed() -> None:
    assert (
        error_words(ValueError(" A page\x1b is missing. "), (SECRET,)) == "A page\ufffd is missing."
    )
    assert error_words(ValueError(), (SECRET,)) is None


def test_the_error_of_a_half_done_run_never_repeats_what_was_typed(stories: Stories) -> None:
    ending = half_done(stories, f"Not created: {pydantic_error()}")

    assert ending.detail
    assert SECRET not in ending.detail


def test_an_error_without_the_passphrase_keeps_its_words(stories: Stories) -> None:
    ending = failed(stories, ValueError("wrong: correct  horse"), MAKING)

    assert ending.detail == "ValueError: wrong: correct  horse"


def test_the_error_text_can_not_steer_the_terminal(stories: Stories) -> None:
    ending = failed(stories, ValueError("a\x1b[2Jb\nc"), MAKING)

    assert ending.detail is not None
    assert "\x1b" not in ending.detail
    assert "\n" in ending.detail


def test_the_error_text_keeps_letters_and_spaces_of_every_language(stories: Stories) -> None:
    words = "Facture\u00a02026 \u8cc7\u6599\u3000\u4e00 co\u00adop"

    assert failed(stories, ValueError(words), MAKING).detail == f"ValueError: {words}"


def test_the_error_names_its_cause(stories: Stories) -> None:
    ending = failed(stories, wrapped(PermissionError(errno.EACCES, "no", "/a/b")), READING)

    assert ending.detail is not None
    first, second = ending.detail.splitlines()
    assert first == "PermissionError: unable to read input file: /a/b"
    assert second.startswith("PermissionError: [Errno")


def test_errors_that_cause_each_other_come_to_an_end(stories: Stories) -> None:
    first, second = ValueError("a"), ValueError("b")
    first.__cause__, second.__cause__ = second, first

    assert failed(stories, first, MAKING).detail == "ValueError: a\nValueError: b"
    assert stories.failures[0].code == "RUNTIME_ERROR"


def test_implicit_context_can_explain_an_error_without_supplying_its_code(stories: Stories) -> None:
    error = RuntimeError("destination decrypt signature passphrase")
    error.__context__ = CommandError("AUTH_SIGNATURE_INVALID", "previous attempt")

    ending = failed(stories, caused(ValueError("failed"), error), MAKING)

    assert ending.detail and "previous attempt" in ending.detail
    (failure,) = stories.failures
    assert (failure.code, failure.stage) == ("RUNTIME_ERROR", "Create and check PDFs")


# Was it saved


def fill(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "qr_document.pdf").write_bytes(b"pdf")


@pytest.mark.parametrize("relative", ["backup-1", "new/deep/backup-1"])
def test_new_files_are_evidence_of_only_the_run_that_wrote_them(
    tmp_path: Path, relative: str
) -> None:
    folder = tmp_path / relative
    check = SaveCheck.before(folder)
    assert check.after() == "nothing"
    fill(folder)
    assert check.after() == "there"
    assert SaveCheck.before(folder).after() == "nothing"


def test_an_empty_folder_was_saved_to_when_it_holds_files(tmp_path: Path) -> None:
    (tmp_path / "restored").mkdir()
    check = SaveCheck.before(tmp_path / "restored")
    assert check.after() == "nothing"

    fill(tmp_path / "restored")

    assert check.after() == "there"


def test_an_old_file_was_replaced_or_not(tmp_path: Path) -> None:
    kit = tmp_path / "kit.pdf"
    kit.write_bytes(b"old")
    check = SaveCheck.before(kit)
    assert check.after() == "nothing"

    (tmp_path / "new.pdf").write_bytes(b"new kit")
    (tmp_path / "new.pdf").replace(kit)

    assert check.after() == "there"


def test_a_drive_that_is_gone_can_not_be_asked(tmp_path: Path) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    check = SaveCheck.before(drive / "backup-1")

    shutil.rmtree(drive)
    assert check.after() == "unknown"

    drive.write_bytes(b"no folder")
    assert check.after() == "unknown"


def test_another_drive_in_the_same_place_can_not_be_asked(tmp_path: Path) -> None:
    check = SaveCheck.before(tmp_path / "backup-1")
    assert check.device is not None

    assert replace(check, device=check.device + 1).after() == "unknown"


def test_a_place_that_can_not_be_looked_at_is_unknown_and_no_error() -> None:
    assert SaveCheck.before(Path("/nowhere/\0")).after() == "unknown"


def test_a_folder_that_was_there_and_is_gone_is_unknown(tmp_path: Path) -> None:
    fill(tmp_path / "backup-1")
    check = SaveCheck.before(tmp_path / "backup-1")

    shutil.rmtree(tmp_path / "backup-1")

    assert check.after() == "unknown"


def test_another_folder_in_place_of_the_old_one_is_unknown(tmp_path: Path) -> None:
    fill(tmp_path / "backup-1")
    check = SaveCheck.before(tmp_path / "backup-1")

    (tmp_path / "backup-1").rename(tmp_path / "moved")
    fill(tmp_path / "backup-1")

    assert check.after() == "unknown"


def test_nobody_knows_when_no_place_was_noted() -> None:
    assert SaveWatch().after() == "unknown"


def test_the_place_is_noted_again_just_before_saving(tmp_path: Path) -> None:
    watch = SaveWatch()
    watch.expect(tmp_path / "backup-1")
    # Somebody else makes it in the meantime. The core refuses to save there.
    fill(tmp_path / "backup-1")
    watch.expect(tmp_path / "backup-1")

    assert watch.after() == "nothing"


def test_one_saved_place_is_enough_to_not_run_again(tmp_path: Path) -> None:
    watch = SaveWatch(tmp_path / "update-01")
    watch.expect(tmp_path / "update-01-recovery-sheets")
    assert watch.after() == "nothing"

    fill(tmp_path / "update-01")

    assert watch.after() == "there"


# Whether the test of the key failed


TESTING = RunProgress(
    stages=("Create and check PDFs", "Test the key", "Save"),
    stage_index=1,
    testing=True,
)


@pytest.mark.parametrize(
    ("test", "words"),
    (
        pytest.param(
            KeyTest(sheets=(1, 2), key_is_back=True),
            "the shards give another passphrase",
            id="key and no backup",
        ),
        pytest.param(KeyTest(), "", id="nothing read and no words"),
    ),
)
def test_a_failure_while_the_key_is_tested_is_a_failed_test(
    stories: Stories, test: KeyTest, words: str
) -> None:
    progress = replace(TESTING, test=test)

    ending = failed(stories, ValueError(words), progress)

    assert ending.kind == ("failed_before_saving" if words else "no_usable_result")
    assert key_test_failed(ending, progress)


def test_a_run_that_ends_its_test_without_a_result_failed_it(stories: Stories) -> None:
    ending = ending_from_result(None, progress=TESTING, saved="nothing", stories=stories)

    assert key_test_failed(ending, TESTING)


def test_a_failure_after_the_backup_was_opened_is_no_failed_test(stories: Stories) -> None:
    progress = replace(TESTING, test=KeyTest(backup_is_open=True))

    assert not key_test_failed(failed(stories, ValueError("late"), progress), progress)


def test_a_stop_during_the_test_is_no_failed_test(stories: Stories) -> None:
    progress = replace(TESTING, test=KeyTest(sheets=(1,))).as_stopping()

    ending = ending_from_stop(progress=progress, stories=stories)

    assert ending.kind == "stopped"
    assert not key_test_failed(ending, progress)


def test_a_run_that_says_it_saved_did_not_fail_its_test(stories: Stories) -> None:
    progress = replace(SAVING, testing=True, test=KeyTest())

    ending = ending_from_result(succeeded(2), progress=progress, saved="nothing", stories=stories)

    assert not key_test_failed(ending, progress)


# Whether the run ended well


def test_only_a_run_that_saved_everything_ended_well() -> None:
    story = RunStory(title="", sentence="")
    kinds = {kind for part in get_args(EndingKind) for kind in get_args(part)}

    well = {kind for kind in kinds if ended_well(RunEnding(kind=kind, story=story, saved="there"))}

    assert well == {"done", "done_with_notes", "done_uncounted"}
