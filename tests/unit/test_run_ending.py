"""How a run ended, and what that allows the user to do next."""

from __future__ import annotations

import errno
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from ethernity.core.failures import FailureInfo
from ethernity.render.errors import RenderValidationError
from ethernity.security import DisposableWorkerError
from ethernity.tasks.endings import RunStory, StoryAct, StoryButton, StoryStep
from ethernity.tasks.models import (
    CreatedDocument,
    TaskExecutionResult,
    TaskIssue,
    TaskValidationError,
)
from ethernity.tasks.run_ending import (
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
from ethernity.tasks.run_progress import KeyTest, RunProgress, StageProgress
from ethernity.tasks.shown_text import shown_text

SECRET = "correct horse battery staple"
READING = RunProgress(
    stages=(StageProgress("Read files", "running"), StageProgress("Save", "waiting"))
)
MAKING = RunProgress(
    stages=(
        StageProgress("Read files", "done"),
        StageProgress("Create and check PDFs", "running"),
        StageProgress("Save", "waiting"),
    ),
    document="guide",
    pdfs=6,
)
SAVING = RunProgress(
    stages=(StageProgress("Read files", "done"), StageProgress("Save", "running")),
    can_stop=False,
)
REDUCED = TaskIssue(code="BACKUP_QR_CHUNK_SIZE_REDUCED", message="Smaller.", severity="warning")


@dataclass
class Stories:
    """Offers every way to run again, always. ``run_ending`` has to know when that is wrong."""

    failures: list[RunFailure] = field(default_factory=list)
    marked: tuple[Path, ...] = (Path("/a"),)
    folder: Path = Path("/out/backup-1")
    reports_pdfs: bool = True
    error: str = ""

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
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
            first_button=first,
        )


@pytest.fixture
def stories() -> Stories:
    return Stories()


def succeeded(*pages: int | None) -> TaskExecutionResult:
    documents = tuple(
        CreatedDocument(Path(f"backup-1/{number}.pdf"), "sheet", count)
        for number, count in enumerate(pages)
    )
    return TaskExecutionResult(status="succeeded", message="Created.", documents=documents)


def acts(ending: RunEnding) -> list[StoryAct]:
    return [button.act for button in ending.story.buttons]


def steps(ending: RunEnding) -> list[str]:
    return [step.text for step in ending.story.steps]


def failed(
    stories: Stories, error: Exception, progress: RunProgress, saved: SavedState = "nothing"
) -> RunEnding:
    return ending_from_error(
        error, progress=progress, saved=saved, stories=stories, secrets=(SECRET, None, "")
    )


# The ten endings


def test_1_success(stories: Stories) -> None:
    result = succeeded(2, 1)

    ending = ending_from_result(result, progress=SAVING, saved="there", stories=stories)

    assert (ending.kind, ending.result, ending.detail) == ("done", result, None)


def test_2_success_with_something_to_know(stories: Stories) -> None:
    progress = replace(SAVING, warnings=(REDUCED,))

    ending = ending_from_result(succeeded(2), progress=progress, saved="there", stories=stories)

    assert ending.kind == "done_with_notes"


def test_2_something_that_is_no_warning_does_not_change_a_success(stories: Stories) -> None:
    fits = REDUCED.model_copy(update={"severity": "info"})
    progress = replace(SAVING, warnings=(fits,))

    ending = ending_from_result(succeeded(2), progress=progress, saved="there", stories=stories)

    assert ending.kind == "done"


def test_3_success_without_page_counts(stories: Stories) -> None:
    ending = ending_from_result(succeeded(2, None), progress=SAVING, saved="there", stories=stories)

    assert ending.kind == "done_uncounted"


def test_4_only_a_part_was_made(stories: Stories) -> None:
    result = succeeded(2).model_copy(update={"status": "partially_succeeded"})

    ending = ending_from_result(result, progress=SAVING, saved="there", stories=stories)

    assert ending.kind == "partly_done"


def half_done(stories: Stories, words: str) -> RunEnding:
    """A run that saved its update, while ``words`` say why the new sheets were not made."""

    result = succeeded(2).model_copy(update={"status": "partially_succeeded"})
    stories.error = words
    return ending_from_result(
        result, progress=SAVING, saved="there", stories=stories, secrets=(SECRET, None)
    )


def test_4_the_error_of_the_part_that_failed_can_be_shown(stories: Stories) -> None:
    ending = half_done(stories, "Not created: the disk\x1b is full\nsheet 2")

    assert ending.detail == "Not created: the disk\ufffd is full\nsheet 2"
    assert ending.story.error == ""


def with_only(left: int) -> TaskExecutionResult:
    """A success that made two PDFs and still found ``left`` of them."""

    whole = succeeded(None, None)
    paths = tuple(document.path for document in whole.documents)
    return whole.model_copy(update={"output_paths": paths, "documents": whole.documents[:left]})


@pytest.mark.parametrize(
    ("left", "saved", "kind"),
    [
        (2, "there", "done_uncounted"),
        (2, "unknown", "done_uncounted"),
        (1, "there", "partly_done"),
        (1, "unknown", "partly_done"),
        (0, "there", "partly_done"),
        (0, "unknown", "save_unknown"),
    ],
)
def test_4_and_9_pdfs_that_are_gone_are_no_plain_success(
    stories: Stories, left: int, saved: SavedState, kind: EndingKind
) -> None:
    ending = ending_from_result(with_only(left), progress=SAVING, saved=saved, stories=stories)

    assert ending.kind == kind
    assert ending.saved == ("unknown" if kind == "save_unknown" else "there")
    assert acts(ending) == ["go_back"]


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_1_a_task_that_does_not_report_pdfs_misses_none(
    stories: Stories, saved: SavedState
) -> None:
    stories.reports_pdfs = False

    ending = ending_from_result(with_only(0), progress=SAVING, saved=saved, stories=stories)

    assert ending.kind == "done"


@pytest.mark.parametrize("reports_pdfs", [True, False])
@pytest.mark.parametrize("status", ["succeeded", "partially_succeeded"])
@pytest.mark.parametrize("left", [0, 1, 2])
def test_a_success_that_left_nothing_is_no_success(
    stories: Stories, left: int, status: str, reports_pdfs: bool
) -> None:
    stories.reports_pdfs = reports_pdfs
    result = with_only(left).model_copy(update={"status": status})

    ending = ending_from_result(result, progress=SAVING, saved="nothing", stories=stories)

    assert (ending.kind, ending.saved) == ("saved_not_found", "unknown")
    assert acts(ending) == ["go_back"]


@pytest.mark.parametrize("status", ["succeeded", "partially_succeeded"])
@pytest.mark.parametrize("warnings", [(), (REDUCED,)])
@pytest.mark.parametrize("pages", [2, None])
def test_1_to_4_no_second_run_when_something_was_saved(
    stories: Stories, status: str, warnings: tuple[TaskIssue, ...], pages: int | None
) -> None:
    result = succeeded(pages).model_copy(update={"status": status})

    ending = ending_from_result(
        result, progress=replace(SAVING, warnings=warnings), saved="there", stories=stories
    )

    assert acts(ending) == ["go_back"]
    assert steps(ending) == ["Read files", "go_back"]
    assert ending.story.first_button == "go_back"


def test_5_stopped(stories: Stories) -> None:
    ending = ending_from_stop(progress=MAKING.as_stopping(), stories=stories)

    assert (ending.kind, ending.saved, ending.result) == ("stopped", "nothing", None)
    assert acts(ending) == ["try_again", "start_again", "go_back"]
    assert steps(ending) == ["Read files", "try_again", "start_again", "go_back"]


def test_5_a_result_that_says_it_was_stopped(stories: Stories) -> None:
    result = TaskExecutionResult(status="cancelled", message="Stopped.")

    ending = ending_from_result(
        result, progress=MAKING.as_stopping(), saved="unknown", stories=stories
    )

    assert ending.kind == "stopped"


@pytest.mark.parametrize("looked", ["nothing", "there", "unknown"])
def test_6_failed_before_saving_saved_nothing_whatever_is_there(
    stories: Stories, looked: SavedState
) -> None:
    ending = failed(stories, ValueError("no"), MAKING, looked)

    assert (ending.kind, ending.saved) == ("failed_before_saving", "nothing")
    assert "try_again" in acts(ending)
    assert ending.detail == "ValueError: no"


def test_7_failed_while_saving_and_nothing_is_there(stories: Stories) -> None:
    ending = failed(stories, OSError(errno.EIO, "io"), SAVING, "nothing")

    assert (ending.kind, ending.saved) == ("failed_while_saving", "nothing")
    assert "try_again" in acts(ending)


@pytest.mark.parametrize(
    ("saved", "kind"), [("there", "saved_not_confirmed"), ("unknown", "save_unknown")]
)
def test_8_and_9_no_second_run_when_the_first_may_have_been_saved(
    stories: Stories, saved: SavedState, kind: EndingKind
) -> None:
    ending = failed(stories, OSError(errno.EIO, "io"), SAVING, saved)

    assert (ending.kind, ending.saved) == (kind, saved)
    assert acts(ending) == ["go_back"]
    assert steps(ending) == ["Read files", "go_back"]
    assert ending.story.first_button == "go_back"
    assert stories.failures[0].saved == saved


@pytest.mark.parametrize("result", [None, "done", {"status": "succeeded"}])
def test_10_the_run_ended_without_an_answer(stories: Stories, result: object) -> None:
    ending = ending_from_result(result, progress=SAVING, saved="unknown", stories=stories)

    assert (ending.kind, ending.result, ending.saved) == ("no_usable_result", None, "unknown")
    assert ending.detail
    assert acts(ending) == ["go_back"]


def test_10_an_error_without_words_still_has_a_name(stories: Stories) -> None:
    ending = failed(stories, RuntimeError(), MAKING)

    assert (ending.kind, ending.detail) == ("no_usable_result", "RuntimeError")


def test_a_result_that_says_it_failed_is_a_failure(stories: Stories) -> None:
    result = TaskExecutionResult(
        status="failed", message="It broke.", failure=FailureInfo(code="NOT_FOUND")
    )

    ending = ending_from_result(result, progress=SAVING, saved="there", stories=stories)

    assert (ending.kind, ending.detail) == ("saved_not_confirmed", "It broke.")
    assert stories.failures[0].info.code == "NOT_FOUND"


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
        (OSError(errno.ENXIO, "gone", "/a/b"), READING, "file_unreadable"),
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
        (READING, BROKEN, "/home/ada/legal/old/trust.pdf", "file_unreadable"),
        (READING, GONE, "/home/ada/paper/list.txt", "file_missing"),
        # Something else: the settings, a font, a temporary file.
        (READING, GONE, "/home/ada/paper/settings.toml", "other"),
        (READING, REFUSED, "/home/ada/.config/settings.toml", "other"),
        (READING, BROKEN, "/home/ada/.config/settings.toml", "other"),
        (READING, GONE, "/home/ada/legal-old/trust.pdf", "other"),
        (MAKING, GONE, "/app/fonts/sans.ttf", "other"),
        (MAKING, REFUSED, "/var/tmp/x", "other"),
        (SAVING, BROKEN, "/app/fonts/sans.ttf", "other"),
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


@pytest.mark.parametrize("progress", [READING, MAKING, SAVING], ids=["read", "make", "save"])
@pytest.mark.parametrize(
    "number",
    [
        errno.EMFILE,
        errno.EAGAIN,
        errno.EPIPE,
        errno.ENOMEM,
        errno.ECONNRESET,
        errno.ELOOP,
        errno.EEXIST,
        errno.EINVAL,
    ],
    ids=errno.errorcode.get,
)
def test_an_error_that_is_not_about_the_drive_does_not_blame_it(
    stories: Stories, number: int, progress: RunProgress
) -> None:
    failed(stories, OSError(number, "no", "/a/b"), progress)
    failed(stories, caused(ValueError("in use"), OSError(number, "no")), progress)

    assert [failure.reason for failure in stories.failures] == ["other", "other"]


@pytest.mark.parametrize("progress", [READING, MAKING], ids=["read", "make"])
@pytest.mark.parametrize("number", [errno.EACCES, errno.EPERM, errno.ENOENT, None])
def test_a_refusal_that_names_no_path_blames_nothing(
    stories: Stories, number: int | None, progress: RunProgress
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
        (EOFError(), "other"),
    ],
)
def test_a_pdf_is_only_unreadable_when_it_was_looked_at(
    stories: Stories, worker: Exception, reason: str
) -> None:
    if not isinstance(worker, DisposableWorkerError):
        worker = caused(DisposableWorkerError("worker could not start"), worker)

    failed(stories, caused(RenderValidationError(str(worker)), worker), MAKING)

    assert stories.failures[0].reason == reason


def test_an_error_of_the_disk_without_a_number_explains_nothing(stories: Stories) -> None:
    failed(stories, OSError("strange"), MAKING)

    assert stories.failures[0].reason == "other"


def test_a_failure_says_where_it_happened(stories: Stories) -> None:
    failed(stories, wrapped(PermissionError(errno.EACCES, "no", "/a/b.pdf")), READING)
    failed(stories, RenderValidationError("layout"), MAKING)

    file, document = stories.failures
    assert (file.stage, file.path) == ("Read files", Path("/a/b.pdf"))
    assert (document.stage, document.document) == ("Create and check PDFs", "guide")


def test_a_refused_choice_keeps_its_own_words(stories: Stories) -> None:
    issue = TaskIssue(code="BACKUP_FILES_REQUIRED", message="Choose files.", section="files")

    failed(stories, TaskValidationError(issue), READING)

    (failure,) = stories.failures
    assert (failure.reason, failure.message) == ("not_ready", "Choose files.")
    assert failure.info.code == "BACKUP_FILES_REQUIRED"


# Whether the task is over


@pytest.mark.parametrize(
    ("saved", "acts", "over"),
    [
        ("there", ("open_pdfs",), True),
        ("there", ("only_sheets", "open_pdfs"), True),
        ("there", ("open_folder", "go_back"), False),
        ("unknown", ("go_back",), False),
        ("nothing", ("choose_folder", "try_again"), False),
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


def from_it(error: Exception) -> Exception:
    try:
        raise RuntimeError(f"not valid: {error}") from error
    except RuntimeError as outer:
        return outer


def hiding_it(error: Exception) -> Exception:
    try:
        try:
            raise error
        except ValidationError as inner:
            raise RuntimeError(f"not valid: {inner}") from None
    except RuntimeError as outer:
        return outer


def quoting_only_the_value(error: Exception) -> Exception:
    try:
        try:
            raise error
        except ValidationError:
            raise RuntimeError(f"can't use {SECRET}") from None
    except RuntimeError as outer:
        return outer


def copied(error: Exception) -> Exception:
    return RuntimeError(f"worker failed: {error}")


@pytest.mark.parametrize(
    "wrap", [lambda error: error, from_it, hiding_it, quoting_only_the_value, copied]
)
def test_what_was_typed_is_never_in_the_error(
    stories: Stories, wrap: Callable[[Exception], Exception]
) -> None:
    ending = ending_from_error(
        wrap(pydantic_error()), progress=MAKING, saved="nothing", stories=stories
    )

    assert ending.detail
    assert SECRET not in ending.detail
    assert SECRET not in repr(ending)
    assert SECRET not in repr(stories.failures)


def cleaned(secret: str) -> str:
    return "".join(char if char.isprintable() else "\N{REPLACEMENT CHARACTER}" for char in secret)


def shown(secret: str) -> str:
    return shown_text(secret)


def with_single_spaces(secret: str) -> str:
    return " ".join(secret.split())


def in_quotes(secret: str) -> str:
    return f"'{secret}'"


def inside_another_repr(secret: str) -> str:
    return repr(f'"{secret}"')


@pytest.mark.parametrize(
    "quote",
    [str, repr, ascii, cleaned, shown, with_single_spaces, in_quotes, inside_another_repr],
)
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
        "horse's battery",
        "correct\nhorse\x1bbattery",
        'horse\'s "battery"',
        "horse\\battery",
        "horse\\",
    ],
    ids=ascii,
)
def test_a_passphrase_that_is_known_is_never_in_the_error(
    stories: Stories, secret: str, quote: Callable[[str], str]
) -> None:
    words = f"wrong: {quote(secret)} was typed"

    plain = ending_from_error(
        ValueError(words), progress=MAKING, saved="nothing", stories=stories, secrets=(secret,)
    )
    refused = ending_from_error(
        TaskValidationError(TaskIssue(code="X", message=words)),
        progress=MAKING,
        saved="nothing",
        stories=stories,
        secrets=(secret,),
    )
    told = ending_from_result(
        TaskExecutionResult(status="failed", message=words),
        progress=MAKING,
        saved="nothing",
        stories=stories,
        secrets=(secret,),
    )

    for ending in (plain, refused, told):
        assert ending.detail
        assert "horse" not in ending.detail
        assert "was typed" in ending.detail.splitlines()[-1]
        assert ending.kind == "failed_before_saving"
    assert "horse" not in repr(stories.failures)


@pytest.mark.parametrize("quote", [str, repr, ascii, cleaned, with_single_spaces])
def test_the_words_of_an_error_never_repeat_the_passphrase(quote: Callable[[str], str]) -> None:
    secret = "correct\u3000horse\tna\u00efve"

    assert error_words(ValueError(f"wrong: {quote(secret)}"), (None, secret)) is None


def test_the_words_of_an_error_are_shown_when_they_hold_nothing_that_was_typed() -> None:
    assert (
        error_words(ValueError(" A page\x1b is missing. "), (SECRET,)) == "A page\ufffd is missing."
    )
    assert error_words(ValueError(), (SECRET,)) is None
    assert error_words(from_it(pydantic_error()), ()) is None


@pytest.mark.parametrize("quote", [str, repr, ascii, cleaned, with_single_spaces])
def test_the_error_of_a_half_done_run_never_repeats_the_passphrase(
    stories: Stories, quote: Callable[[str], str]
) -> None:
    ending = half_done(stories, f"Not created: {quote(SECRET)} is wrong")

    assert ending.detail
    assert "horse" not in ending.detail
    assert "horse" not in repr(ending)
    assert "horse" not in ending.story.error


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


# Was it saved


def fill(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "qr_document.pdf").write_bytes(b"pdf")


def test_a_new_folder_was_saved(tmp_path: Path) -> None:
    check = SaveCheck.before(tmp_path / "backup-1")
    assert check.after() == "nothing"

    fill(tmp_path / "backup-1")

    assert check.after() == "there"


def test_a_folder_in_a_folder_that_is_still_to_be_made(tmp_path: Path) -> None:
    check = SaveCheck.before(tmp_path / "new" / "deep" / "backup-1")
    assert check.after() == "nothing"

    fill(tmp_path / "new" / "deep" / "backup-1")

    assert check.after() == "there"


def test_a_folder_that_was_there_before_is_not_from_this_run(tmp_path: Path) -> None:
    fill(tmp_path / "backup-1")

    assert SaveCheck.before(tmp_path / "backup-1").after() == "nothing"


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
    stages=(
        StageProgress("Create and check PDFs", "done"),
        StageProgress("Test the key", "running"),
        StageProgress("Save", "waiting"),
    ),
    testing=True,
)
OPENED = KeyTest(sheets=(1, 2), key_is_back=True, backup_is_open=True)


@pytest.mark.parametrize(
    "test",
    (
        KeyTest(),
        KeyTest(sheets=(1,)),
        KeyTest(sheets=(1, 2)),
        replace(OPENED, backup_is_open=False),
    ),
    ids=("nothing read", "one shard read", "no key", "key and no backup"),
)
@pytest.mark.parametrize("words", ("the shards give another passphrase", ""))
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


@pytest.mark.parametrize("test", (OPENED, KeyTest(backup_is_open=True)), ids=("sheets", "none"))
def test_a_failure_after_the_backup_was_opened_is_no_failed_test(
    stories: Stories, test: KeyTest
) -> None:
    progress = replace(TESTING, test=test)

    assert not key_test_failed(failed(stories, ValueError("late"), progress), progress)


@pytest.mark.parametrize("progress", (READING, MAKING), ids=("reading", "making"))
def test_a_failure_before_the_test_is_no_failed_test(
    stories: Stories, progress: RunProgress
) -> None:
    assert not key_test_failed(failed(stories, ValueError("early"), progress), progress)


def test_a_stop_during_the_test_is_no_failed_test(stories: Stories) -> None:
    progress = replace(TESTING, test=KeyTest(sheets=(1,))).as_stopping()

    ending = ending_from_stop(progress=progress, stories=stories)

    assert ending.kind == "stopped"
    assert not key_test_failed(ending, progress)


@pytest.mark.parametrize("test", (KeyTest(), OPENED), ids=("not opened", "opened"))
@pytest.mark.parametrize("saved", ("nothing", "there", "unknown"))
def test_a_failure_while_saving_is_no_failed_test(
    stories: Stories, test: KeyTest, saved: SavedState
) -> None:
    progress = replace(SAVING, testing=True, test=test)

    ending = failed(stories, ValueError("disk"), progress, saved)

    assert not key_test_failed(ending, progress)


@pytest.mark.parametrize("saved", ("nothing", "there", "unknown"))
def test_a_run_that_saved_did_not_fail_its_test(stories: Stories, saved: SavedState) -> None:
    progress = replace(SAVING, testing=True, test=OPENED)

    ending = ending_from_result(succeeded(2), progress=progress, saved=saved, stories=stories)

    assert not key_test_failed(ending, progress)


# Whether the run ended well


@pytest.mark.parametrize(
    ("kind", "well"),
    [
        ("done", True),
        ("done_with_notes", True),
        ("done_uncounted", True),
        ("partly_done", False),
        ("save_unknown", False),
        ("saved_not_found", False),
        ("stopped", False),
        ("failed_before_saving", False),
        ("failed_while_saving", False),
        ("saved_not_confirmed", False),
        ("no_usable_result", False),
    ],
)
def test_only_a_run_that_saved_everything_ended_well(kind: EndingKind, well: bool) -> None:
    ending = RunEnding(kind=kind, story=RunStory(title="", sentence=""), saved="there")

    assert ended_well(ending) is well
