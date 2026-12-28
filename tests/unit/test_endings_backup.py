"""What New backup says before, during and after its run."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError, PyPdfError

from ethernity.core.failures import FailureInfo
from ethernity.tasks import backup as backup_task
from ethernity.tasks.backup import BackupTaskState, lost_sheets_warning
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.endings import RunStory, StoryAct, StoryButton, StoryStep, StoryText
from ethernity.tasks.endings.backup import BackupStories
from ethernity.tasks.file_scan import InputMeasure
from ethernity.tasks.models import (
    CreatedDocument,
    TaskExecutionResult,
    TaskIssue,
    TaskResultDetail,
)
from ethernity.tasks.page_plan import BackupCount, DocumentPages, PagePlan
from ethernity.tasks.run_ending import (
    FailureReason,
    RunEnding,
    RunFailure,
    SavedState,
    SaveWatch,
    SuccessKind,
    ending_from_result,
)
from ethernity.tasks.run_progress import RunProgress, StageProgress
from ethernity.workflows.execution import BackupExecutionResult

FILES = Path("/home/ada/legal")
# With the drive that Windows adds to it, because a story names its whole place.
OUT = Path("/home/ada/paper").absolute()
STAGES = ("Read files", "Encrypt backup", "Create and check PDFs", "Test the key", "Save")
SHEETS = tuple(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in (1, 2, 3))
PLAN = PagePlan(
    documents=(
        DocumentPages(kind="backup", pages=14),
        DocumentPages(kind="guide", pages=54),
        DocumentPages(kind="inventory", pages=2),
        *SHEETS,
    ),
    exact=False,
)
MEASURE = InputMeasure(files=8, bytes=56_800, problem=None, complete=True)
COUNT = BackupCount(key="key", measure=MEASURE, plan=PLAN)
NOTHING_SAVED = StoryText("Nothing was saved", "Everything you chose is still there.")


def stories(count: BackupCount = COUNT, **choices: object) -> BackupStories:
    state = BackupTaskState(input_dirs=[FILES], output_dir=OUT, **choices)
    return BackupStories.of(state, count)


def at(stage: str | None, **facts: object) -> RunProgress:
    """The moment at which ``stage`` runs."""

    index = STAGES.index(stage) if stage is not None else -1
    states = ("done", "running", "waiting")
    return RunProgress(
        stages=tuple(
            StageProgress(name, states[1 + (place > index) - (place < index)])
            for place, name in enumerate(STAGES)
        ),
        pdfs=6,
        **facts,
    )


def failure(
    reason: FailureReason = "other",
    *,
    saved: SavedState = "nothing",
    progress: RunProgress,
    path: Path | None = None,
    message: str | None = None,
) -> RunFailure:
    return RunFailure(
        reason=reason,
        saved=saved,
        stage=progress.stage,
        info=FailureInfo(code="RUNTIME_ERROR"),
        document=progress.document,
        path=path,
        message=message,
    )


def stage_marks(story: RunStory) -> list[tuple[str, str | None]]:
    return [(step.text, step.state) for step in story.steps]


def acts(story: RunStory) -> list[StoryAct]:
    return [button.act for button in story.buttons]


# Losing sheets


@pytest.mark.parametrize(
    ("needed", "printed", "own", "words"),
    [
        (2, 3, False, "Lose 2 of the 3 shards and nobody can open this backup again."),
        (3, 5, False, "Lose 3 of the 5 shards and nobody can open this backup again."),
        (3, 3, False, "Lose 1 of the 3 shards and nobody can open this backup again."),
        (1, 3, False, "Lose all 3 shards and nobody can open this backup again."),
        (1, 1, False, "Lose the shard and nobody can open this backup again."),
        (2, 3, True, "Lose 2 of the 3 shards and only your own passphrase opens this backup."),
    ],
)
def test_how_many_sheets_can_be_lost(needed: int, printed: int, own: bool, words: str) -> None:
    quorum = SheetQuorum(required=needed, total=printed)

    assert lost_sheets_warning(quorum, own_passphrase=own) == words


def test_without_sheets_the_guide_is_what_can_not_be_lost() -> None:
    made = lost_sheets_warning(None, own_passphrase=False)
    own = lost_sheets_warning(None, own_passphrase=True)

    assert made == "Lose the recovery guide and nobody can open this backup again."
    assert own == "Lose the recovery guide and only your own passphrase opens this backup."


# The last look


def test_the_last_look_says_what_is_made_and_where() -> None:
    story = stories().confirm()

    assert story.title == "Create this backup?"
    assert story.sentence == "8 files, 56.8 KB, encrypted"
    assert story.outcomes == (StoryText("6 PDFs", "about 73 pages"),)
    assert [note.text for note in story.notes] == [
        "Lose 2 of the 3 shards and nobody can open this backup again."
    ]
    assert [button.label for button in story.buttons] == ["Create 6 PDFs", "Go back"]
    assert story.first_button == "create"
    assert not story.risky
    assert story.folder is not None
    assert story.folder.parent == OUT
    assert story.place_words == (f"{OUT}{os.sep}", f"backup-\u2039id\u203a{os.sep}")


def test_a_place_is_whole_also_when_the_run_names_it_from_where_the_app_is() -> None:
    folder = Path("paper", "backup-5ffffa67f89e4309")
    seen = result(14)
    relative = seen.model_copy(update={"output_paths": (folder / "0.pdf",)})
    running = stories().running(at("Save", folder=folder))
    maybe = stories().failed(
        failure(saved="unknown", progress=at("Save")), at("Save", folder=folder)
    )
    done = stories().done("done", relative, at("Save"))

    assert {story.folder for story in (running, maybe, done)} == {Path.cwd() / folder}


def test_a_story_says_when_its_place_is_a_file() -> None:
    story = RunStory(title="", sentence="", folder=OUT / "kit.pdf", place="file")

    assert story.place_words == (f"{OUT}{os.sep}", "kit.pdf")
    assert RunStory(title="", sentence="").place_words is None


def test_a_real_name_with_angle_brackets_stays_as_it_is() -> None:
    folder = RunStory(title="", sentence="", folder=OUT / "backup-<old>" / "new <2>")
    sample = RunStory(title="", sentence="", folder=OUT / "<2026>" / "backup-<id>")

    assert folder.place_words == (str(OUT / "backup-<old>") + os.sep, f"new <2>{os.sep}")
    assert sample.place_words == (
        str(OUT / "<2026>") + os.sep,
        f"backup-\u2039id\u203a{os.sep}",
    )


def test_a_story_offers_what_its_buttons_and_steps_do() -> None:
    buttons = (StoryButton("open_pdfs", "Open the PDFs"), StoryButton("only_sheets", "Only shards"))
    steps = (StoryStep("Keep the shards apart"), StoryStep("Test the PDFs", act="test_pdfs"))
    story = RunStory(title="", sentence="", buttons=buttons, steps=steps)

    assert story.offered == {"open_pdfs", "only_sheets", "test_pdfs"}


def test_what_to_do_next_takes_one_line_beside_the_wall() -> None:
    for words in (stories(), replace(stories(), recovery=None)):
        story = words.done("done", result(14), at("Save"))
        assert [step.text for step in story.steps if len(step.detail) > 38] == []


def test_pages_that_are_counted_exactly_are_not_about() -> None:
    count = replace(COUNT, plan=replace(PLAN, exact=True))

    assert stories(count).confirm().outcomes == (StoryText("6 PDFs", "73 pages"),)


def test_the_last_look_works_while_pages_are_still_counted() -> None:
    story = stories(BackupCount(key="key")).confirm()

    assert story.outcomes == (StoryText("6 PDFs"),)
    assert story.sentence == "Encrypted"
    assert story.buttons[0].label == "Create 6 PDFs"


def test_the_own_passphrase_is_not_kept() -> None:
    built = stories(passphrase="correct horse battery staple")

    assert "correct horse" not in repr(built)
    assert "only your own passphrase" in built.confirm().notes[0].text


# The run


def running_detail(built: BackupStories, progress: RunProgress) -> str:
    (step,) = [step for step in built.running(progress).steps if step.state == "running"]
    return step.detail


def test_the_run_shows_its_stages_and_how_to_stop() -> None:
    story = stories().running(at("Encrypt backup"))

    assert (story.title, story.sentence) == (
        "Making your backup",
        "Saved once everything is checked",
    )
    assert [(step.text, step.state) for step in story.steps][:3] == [
        ("Read files", "done"),
        ("Encrypt backup", "running"),
        ("Create and check PDFs", "waiting"),
    ]
    assert story.outcomes == (StoryText("0", "of 6 PDFs"),)
    assert story.hint == "esc stops and saves nothing"


@pytest.mark.parametrize(
    ("facts", "detail"),
    [
        ({"document": "guide"}, "Recovery guide, preparing"),
        ({"document": "guide", "page": 3, "pages": 54}, "Recovery guide, preparing"),
        ({"document": "guide", "page": 54, "pages": 54}, "Recovery guide, checking 54 pages"),
        (
            {"document": "sheet", "document_number": 2, "page": 1, "pages": 1},
            "Shard 2, checking 1 page",
        ),
        ({}, ""),
    ],
)
def test_the_pdf_that_is_made_is_named(facts: dict[str, object], detail: str) -> None:
    assert running_detail(stories(), at("Create and check PDFs", **facts)) == detail


@pytest.mark.parametrize(
    ("choices", "question"),
    [
        ({}, "Do shards 1 and 2 open the backup?"),
        ({"shard_threshold": 3, "shard_count": 5}, "Do shards 1 to 3 open the backup?"),
        ({"shard_threshold": 1, "shard_count": 2}, "Does shard 1 open the backup?"),
        ({"recovery_method": "single_phrase"}, "Does the passphrase open the backup?"),
    ],
)
def test_the_key_test_says_which_sheets_are_tried(
    choices: dict[str, object], question: str
) -> None:
    if "shard_threshold" in choices:
        choices = {"recovery_method": "custom_shards", **choices}

    assert running_detail(stories(**choices), at("Test the key")) == question


def test_saving_can_not_be_stopped() -> None:
    story = stories().running(at("Save", can_stop=False))

    assert story.hint == "Saving. This can't be stopped now."


def test_stopping_says_what_it_waits_for() -> None:
    progress = at("Create and check PDFs", finished=PLAN.documents[:2]).as_stopping()

    story = stories().running(progress)

    assert (story.title, story.sentence) == (
        "Stopping",
        "The step that is running has to end first",
    )
    assert story.hint == "Nothing will be saved."
    assert story.outcomes == (StoryText("2", "of 6 PDFs"),)
    assert stage_marks(story) == [
        ("Read files", "done"),
        ("Encrypt backup", "done"),
        ("Create and check PDFs", "waiting"),
        ("Test the key", "waiting"),
        ("Save", "waiting"),
    ]
    assert story.buttons == ()


# Stopped


@pytest.mark.parametrize(
    ("progress", "sentence"),
    [
        (at(None), "before it began"),
        (at("Read files"), "while reading your files"),
        (at("Encrypt backup"), "while encrypting"),
        (at("Create and check PDFs"), "before the first PDF was done"),
        (at("Create and check PDFs", finished=PLAN.documents[:2]), "after 2 of 6 PDFs"),
        (at("Test the key", finished=PLAN.documents), "after 6 of 6 PDFs"),
    ],
)
def test_stopped_says_how_far_it_was(progress: RunProgress, sentence: str) -> None:
    story = stories().stopped(progress)

    assert (story.title, story.sentence) == ("Stopped", sentence)
    assert story.outcomes == (NOTHING_SAVED,)
    assert [button.label for button in story.buttons] == ["Back to the files", "Start again"]
    assert story.first_button == "go_back"
    assert story.folder is None


def test_stopped_shows_which_stages_were_done() -> None:
    story = stories().stopped(at("Encrypt backup"))

    assert stage_marks(story) == [
        ("Read files", "done"),
        ("Encrypt backup", "waiting"),
        ("Create and check PDFs", "waiting"),
        ("Test the key", "waiting"),
        ("Save", "waiting"),
    ]


# Failed

MAKING_GUIDE = at("Create and check PDFs", finished=PLAN.documents[:1], document="guide")
MAKING_BACKUP = at("Create and check PDFs", document="backup")


@pytest.mark.parametrize(
    ("reason", "progress", "text", "detail", "buttons"),
    [
        (
            "file_refused",
            at("Read files"),
            f"legal{os.sep}trust.pdf can't be opened.",
            "You may not have the right to read it.",
            ["go_back", "try_again"],
        ),
        (
            "file_missing",
            at("Read files"),
            f"legal{os.sep}trust.pdf is no longer there.",
            "It was moved or deleted after you chose it.",
            ["go_back", "try_again"],
        ),
        (
            "file_unreadable",
            at("Read files"),
            f"legal{os.sep}trust.pdf can't be read.",
            "The drive may have been unplugged.",
            ["go_back", "try_again"],
        ),
        (
            "disk_full",
            MAKING_GUIDE,
            "The disk is full.",
            "Make room, or save somewhere else.",
            ["choose_folder", "try_again"],
        ),
        (
            "place_refused",
            MAKING_GUIDE,
            "This folder can't be written to.",
            "You may not have the right to save there.",
            ["choose_folder", "try_again"],
        ),
        (
            "place_gone",
            MAKING_GUIDE,
            "This folder can't be reached.",
            "The drive may have been unplugged.",
            ["choose_folder", "try_again"],
        ),
        (
            "document_unreadable",
            MAKING_GUIDE,
            "The recovery guide can't be read back.",
            "Every PDF is read back before saving.",
            ["try_again", "go_back"],
        ),
        (
            "document_unreadable",
            MAKING_BACKUP,
            "The backup PDF can't be read back.",
            "Larger codes may help.",
            ["larger_codes", "try_again"],
        ),
        (
            "other",
            at("Test the key"),
            "The test with the new pages failed.",
            "They must open the backup before it is saved.",
            ["try_again", "go_back"],
        ),
        (
            "other",
            at("Encrypt backup"),
            "Something unexpected went wrong.",
            "",
            ["try_again", "go_back"],
        ),
    ],
)
def test_a_failure_has_a_reason_and_a_way_on(
    reason: FailureReason, progress: RunProgress, text: str, detail: str, buttons: list[StoryAct]
) -> None:
    path = FILES / "trust.pdf" if reason.startswith("file") else None

    story = stories().failed(failure(reason, progress=progress, path=path), progress)

    assert story.title == "Your backup was not made"
    assert story.reason == StoryText(text, detail)
    assert story.outcomes == (NOTHING_SAVED,)
    assert acts(story) == buttons
    assert story.first_button == buttons[0]
    assert story.hint == "e shows the error itself"
    assert story.folder is None


@pytest.mark.parametrize("saved", ["nothing", "there", "unknown"])
def test_the_stage_that_failed_is_marked(saved: SavedState) -> None:
    progress = at("Save", can_stop=False, finished=PLAN.documents)

    story = stories().failed(failure(saved=saved, progress=progress), progress)

    assert stage_marks(story) == [
        ("Read files", "done"),
        ("Encrypt backup", "done"),
        ("Create and check PDFs", "done"),
        ("Test the key", "done"),
        ("Save", "failed"),
    ]


def test_no_stage_is_marked_when_it_failed_before_the_first() -> None:
    story = stories().failed(failure(progress=at(None)), at(None))

    assert {step.state for step in story.steps} == {"waiting"}


def test_a_failure_says_where_it_was() -> None:
    def sentence(progress: RunProgress) -> str:
        return stories().failed(failure(progress=progress), progress).sentence

    assert sentence(MAKING_GUIDE) == "at PDF 2 of 6"
    assert sentence(at("Read files")) == "It failed at 'Read files'"
    assert sentence(at(None)) == "It failed before it began"


def test_a_file_name_can_not_steer_the_terminal() -> None:
    progress = at("Read files")
    path = FILES / "a\x1b[2J.pdf"

    story = stories().failed(failure("file_missing", progress=progress, path=path), progress)

    assert story.reason is not None
    assert "\x1b" not in story.reason.text
    assert "a\ufffd[2J.pdf" in story.reason.text


def test_a_file_name_keeps_the_spaces_that_a_mac_puts_in_it() -> None:
    progress = at("Read files")
    path = FILES / "Screenshot at 5.33.00\u202fPM.png"

    story = stories().failed(failure("file_missing", progress=progress, path=path), progress)

    assert story.reason is not None
    assert "5.33.00\u202fPM.png" in story.reason.text


def test_a_file_behind_a_link_is_named_without_its_long_path() -> None:
    progress = at("Read files")
    path = Path("/Volumes/Data/elsewhere/legal/trust.pdf")

    story = stories().failed(failure("file_refused", progress=progress, path=path), progress)

    assert story.reason is not None
    assert story.reason.text == "trust.pdf can't be opened."


def test_a_file_without_a_name_is_still_a_sentence() -> None:
    progress = at("Read files")

    story = stories().failed(failure("file_missing", progress=progress), progress)

    assert story.reason is not None
    assert story.reason.text == "One of your files is no longer there."


def test_a_choice_that_no_longer_works_says_so_in_its_own_words() -> None:
    progress = at(None)

    told = stories().failed(failure("not_ready", progress=progress, message="Choose."), progress)
    silent = stories().failed(failure("not_ready", progress=progress), progress)

    assert told.reason == StoryText("Choose.")
    assert silent.reason == StoryText("Something you chose no longer works.")
    assert acts(told)[0] == "go_back"


def test_a_failed_save_that_left_nothing_says_why_nothing_is_half_there() -> None:
    progress = at("Save", can_stop=False, finished=PLAN.documents)

    story = stories().failed(failure("disk_full", progress=progress), progress)

    assert story.outcomes == (
        StoryText("Nothing was saved", "The PDFs are put in place in one move: all or none."),
    )


@pytest.mark.parametrize(
    ("saved", "title", "reason"),
    [
        # "This folder can't be reached" would be wrong here: the PDFs were just found in it.
        ("there", "Your PDFs are there, but the save was not confirmed", None),
        (
            "unknown",
            "Your PDFs may be there",
            StoryText("This folder can't be reached.", "The drive may have been unplugged."),
        ),
    ],
)
def test_pdfs_that_may_be_there_are_looked_at_first(
    saved: SavedState, title: str, reason: StoryText | None
) -> None:
    folder = OUT / "backup-5ffffa67f89e4309"
    progress = at("Save", can_stop=False, finished=PLAN.documents, folder=folder)

    story = stories().failed(failure("place_gone", saved=saved, progress=progress), progress)

    assert (story.title, story.reason) == (title, reason)
    assert story.sentence == "It failed at 'Save'"
    assert acts(story) == ["open_folder", "go_back"]
    assert story.first_button == "open_folder"
    assert story.folder == folder
    assert "Nothing was saved" not in repr(story)


# Done

FOLDER = OUT / "backup-5ffffa67f89e4309"
FINGERPRINT = "5ffffa67f89e4309e1432c57d704be77"


def result(*pages: int | None) -> TaskExecutionResult:
    documents = tuple(
        CreatedDocument(FOLDER / f"{number}.pdf", "sheet", count)
        for number, count in enumerate(pages)
    )
    return TaskExecutionResult(
        status="succeeded",
        message="Backup documents created.",
        documents=documents,
        output_paths=tuple(document.path for document in documents),
        details=(TaskResultDetail(key="doc_hash", label="Full fingerprint", value=FINGERPRINT),),
    )


def test_done_says_what_was_made_and_what_comes_next() -> None:
    story = stories().done("done", result(14, 54, 2, 1, 1, 1), at("Save", can_stop=False))

    assert (story.title, story.sentence) == (
        "Your backup is ready",
        "6 PDFs, 73 pages, all checked",
    )
    assert story.folder == FOLDER
    assert "".join(story.fingerprint) == FINGERPRINT
    assert {len(group) for group in story.fingerprint} == {4}
    assert [step.act for step in story.steps] == [
        "open_pdfs",
        "test_pdfs",
        "copy_fingerprint",
        None,
    ]
    assert story.steps[-1].text == "Keep the shards in different places"
    assert acts(story) == ["open_pdfs"]
    assert story.first_button == "open_pdfs"
    assert story.notes == ()


def test_done_leaves_the_pages_out_when_they_are_not_counted() -> None:
    story = stories().done("done_uncounted", result(14, None, 2), at("Save", can_stop=False))

    assert story.sentence == "3 PDFs, all checked"


def test_done_tells_what_the_run_reported() -> None:
    message = "744 bytes, not 1024. More doesn't fit. It takes more pages."
    warnings = (
        TaskIssue(code="BACKUP_QR_CHUNK_SIZE_REDUCED", message=message, severity="warning"),
        TaskIssue(code="WARNING", message="Something was noted.", severity="warning"),
        TaskIssue(code="BACKUP_QR_CHUNK_SIZE_REDUCED", message="It all fits.", severity="info"),
    )

    story = stories().done("done_with_notes", result(1), at("Save", warnings=warnings))

    assert story.notes == (
        StoryText("QR codes hold less than you asked for", message),
        StoryText("Something was noted."),
    )


def test_without_sheets_the_guide_is_to_be_hidden() -> None:
    story = stories(recovery_method="single_phrase").done("done", result(1, 2), at("Save"))

    assert story.steps[-1].text == "Hide the recovery guide well"


def with_only(there: int) -> TaskExecutionResult:
    """What the task reports when only the last ``there`` of its three PDFs are in the folder."""

    whole = result(14, 54, 1)
    return whole.model_copy(update={"documents": whole.documents[3 - there :]})


WARNED = at(
    "Save",
    can_stop=False,
    folder=FOLDER,
    warnings=(TaskIssue(code="WARNING", message="Something was noted.", severity="warning"),),
)


@pytest.mark.parametrize(
    ("there", "sentence", "missing"),
    [
        (2, "2 of 3 PDFs are there", "0.pdf is missing."),
        (1, "1 of 3 PDFs are there", "2 PDFs are missing."),
        # The folder is there with something in it, but with none of the PDFs.
        (0, "0 of 3 PDFs are there", "3 PDFs are missing."),
    ],
)
def test_a_backup_is_not_ready_when_a_pdf_is_gone(there: int, sentence: str, missing: str) -> None:
    story = stories().done("partly_done", with_only(there), WARNED)

    assert (story.title, story.sentence) == ("Your backup is not complete", sentence)
    assert story.reason == StoryText(
        missing, "The folder may have been moved or changed during the save."
    )
    assert story.outcomes == (
        StoryText("Look for them first", "Another run would make a second backup."),
    )
    assert acts(story) == ["open_folder", "go_back"]
    assert story.first_button == "open_folder"
    assert story.folder == FOLDER
    assert story.notes == (StoryText("Something was noted."),)
    assert story.steps == ()
    assert "checked" not in repr(story)


def test_a_folder_that_can_not_be_reached_after_the_save_may_hold_the_pdfs() -> None:
    story = stories().done("save_unknown", with_only(0), WARNED)

    assert (story.title, story.sentence) == ("Your PDFs may be there", "3 PDFs were made")
    assert story.reason == StoryText(
        "This folder can't be reached.", "The drive may have been unplugged."
    )
    assert story.outcomes == (
        StoryText("Look in the folder first", "Another run would make a second backup."),
    )
    assert acts(story) == ["open_folder", "go_back"]
    assert story.first_button == "open_folder"
    assert story.folder == FOLDER
    assert story.notes == (StoryText("Something was noted."),)


@pytest.mark.parametrize("seen", [0, 2, 3])
def test_a_new_folder_that_is_gone_is_not_offered(seen: int) -> None:
    """Also when the PDFs were still seen a moment before, there is nothing to open now."""

    story = stories().done("saved_not_found", with_only(seen), WARNED)

    assert (story.title, story.sentence) == (
        "Your PDFs are not where they were saved",
        "3 PDFs were made",
    )
    assert story.reason == StoryText(
        "The new folder is gone or empty.", "It may have been moved during the save."
    )
    assert story.outcomes == (
        StoryText("Look for them first", "Another run would make a second backup."),
    )
    assert acts(story) == ["go_back"]
    assert story.first_button == "go_back"
    assert story.folder is None
    assert story.notes == (StoryText("Something was noted."),)


# The PDFs that the task reports


Afterwards = Callable[[Path], object]


@pytest.fixture
def new_folder(tmp_path: Path) -> Path:
    return tmp_path / "out" / "backup-1"


@pytest.fixture
def made(
    tmp_path: Path, new_folder: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., TaskExecutionResult]:
    """Runs the task with PDFs that are made here instead of by the core.

    ``afterwards`` gets the new folder right after the save, before the task looks at it.
    """

    def pdf(name: str, pages: int) -> Path:
        path = new_folder / f"{name}.pdf"
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(width=100, height=100)
        writer.write(path)
        return path

    def run(afterwards: Afterwards = lambda folder: None) -> TaskExecutionResult:
        source = tmp_path / "deed.txt"
        source.write_text("deed")

        def save(request: object) -> BackupExecutionResult:
            new_folder.mkdir(parents=True)
            saved = BackupExecutionResult(
                doc_hash=b"2" * 32,
                qr_path=pdf("backup", 2),
                recovery_path=pdf("guide", 3),
                kit_index_path=pdf("inventory", 1),
                shard_paths=tuple(pdf(f"sheet-{number}", 1) for number in (1, 2)),
                signing_key_shard_paths=(pdf("signing", 1),),
            )
            afterwards(new_folder)
            return saved

        monkeypatch.setattr(backup_task, "execute_backup", save)
        return BackupTaskState(input_paths=[source], output_dir=tmp_path / "out").execute()

    return run


def lose(*names: str) -> Afterwards:
    """The PDFs with these names are deleted. Without names, all of them."""

    def afterwards(folder: Path) -> None:
        for path in folder.iterdir():
            if not names or path.name in names:
                path.unlink()

    return afterwards


@pytest.fixture
def out_of_reach(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Afterwards]:
    """The disk gives an error for the PDFs with these names. Without names, for all of them."""

    def refuse(*names: str, number: int = errno.EIO) -> Afterwards:
        look = os.stat

        def afterwards(folder: Path) -> None:
            def stat(path: Any, *args: Any, **options: Any) -> os.stat_result:
                pdf = Path(path) if isinstance(path, str | os.PathLike) else None
                if pdf and pdf.parent == folder and (not names or pdf.name in names):
                    raise OSError(number, "can't look", str(pdf))
                return look(path, *args, **options)

            monkeypatch.setattr(os, "stat", stat)

        return afterwards

    return refuse


def test_the_pdfs_are_reported_in_the_order_they_are_made(
    made: Callable[..., TaskExecutionResult],
) -> None:
    reported = made()

    assert [(document.kind, document.pages) for document in reported.documents] == [
        ("backup", 2),
        ("guide", 3),
        ("inventory", 1),
        ("sheet", 1),
        ("sheet", 1),
        ("signing_sheet", 1),
    ]
    assert {document.path for document in reported.documents} == set(reported.output_paths)
    printed = {detail.key: detail.value for detail in reported.details}
    assert (printed["backup_pages"], printed["printed_pages"], printed["documents"]) == (2, 9, 6)


def test_a_pdf_that_can_not_be_counted_does_not_spoil_a_saved_backup(
    made: Callable[..., TaskExecutionResult],
) -> None:
    reported = made(lambda folder: (folder / "guide.pdf").write_bytes(b"not a pdf"))

    assert reported.status == "succeeded"
    assert [document.pages for document in reported.documents] == [2, None, None, None, None, None]
    assert [detail.key for detail in reported.details] == ["doc_hash"]


def test_another_error_while_counting_is_raised_as_it_always_was(
    made: Callable[..., TaskExecutionResult], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: Path) -> object:
        raise PyPdfError("too many objects")

    monkeypatch.setattr(backup_task, "PdfReader", broken)

    # `ethernity run backup` shows this error, and it must not say anything else than before.
    with pytest.raises(PyPdfError, match="too many objects"):
        made()


def test_no_pdf_is_opened_when_one_of_them_is_gone(
    made: Callable[..., TaskExecutionResult], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(backup_task, "PdfReader", opened.append)

    reported = made(lose("guide.pdf"))

    assert opened == []
    assert [(document.kind, document.pages) for document in reported.documents] == [
        ("backup", None),
        ("inventory", None),
        ("sheet", None),
        ("sheet", None),
        ("signing_sheet", None),
    ]
    assert len(reported.output_paths) == 6
    assert [detail.key for detail in reported.details] == ["doc_hash"]


@pytest.mark.parametrize("number", [errno.EACCES, errno.EIO, errno.ELOOP], ids=errno.errorcode.get)
@pytest.mark.parametrize("name", ["backup.pdf", "guide.pdf", "inventory.pdf"])
def test_a_pdf_that_can_not_be_looked_at_is_not_gone(
    made: Callable[..., TaskExecutionResult],
    out_of_reach: Callable[..., Afterwards],
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    name: str,
) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(backup_task, "PdfReader", opened.append)

    reported = made(out_of_reach(name, number=number))

    assert reported.status == "succeeded"
    assert {document.path for document in reported.documents} == set(reported.output_paths)
    assert {document.pages for document in reported.documents} == {None}
    assert [detail.key for detail in reported.details] == ["doc_hash"]
    assert opened == []


def test_a_look_that_could_not_be_finished_says_nothing_is_gone(
    made: Callable[..., TaskExecutionResult], out_of_reach: Callable[..., Afterwards]
) -> None:
    """The drive goes away: some PDFs look gone already, and the others can't be looked at."""

    def going_away(folder: Path) -> None:
        lose("backup.pdf", "signing.pdf")(folder)
        out_of_reach("guide.pdf", "sheet-1.pdf", "sheet-2.pdf", "inventory.pdf")(folder)

    reported = made(going_away)

    assert len(reported.documents) == len(reported.output_paths) == 6
    assert [detail.key for detail in reported.details] == ["doc_hash"]


def test_something_else_in_place_of_a_pdf_is_no_pdf(
    made: Callable[..., TaskExecutionResult],
) -> None:
    def replace_guide(folder: Path) -> None:
        lose("guide.pdf")(folder)
        (folder / "guide.pdf").mkdir()

    kinds = [document.kind for document in made(replace_guide).documents]

    assert kinds == ["backup", "inventory", "sheet", "sheet", "signing_sheet"]


def test_a_file_in_place_of_the_folder_holds_no_pdfs(
    made: Callable[..., TaskExecutionResult], tmp_path: Path
) -> None:
    def replace_folder(folder: Path) -> None:
        folder.rename(tmp_path / "moved")
        folder.write_text("something else")

    assert made(replace_folder).documents == ()


@pytest.mark.parametrize("first", [PdfReadError("no pdf"), OSError(errno.EIO, "io"), ValueError()])
def test_nothing_is_counted_after_the_first_pdf_that_can_not_be_read(
    made: Callable[..., TaskExecutionResult], monkeypatch: pytest.MonkeyPatch, first: Exception
) -> None:
    opened: list[str] = []

    def read(path: Path) -> PdfReader:
        opened.append(path.name)
        if path.name == "signing.pdf":
            raise first
        if path.name == "inventory.pdf":
            # This one is not caught, so it must not be reached.
            raise PyPdfError("too many objects")
        return PdfReader(path)

    monkeypatch.setattr(backup_task, "PdfReader", read)

    reported = made()

    assert opened == ["backup.pdf", "guide.pdf", "sheet-1.pdf", "sheet-2.pdf", "signing.pdf"]
    assert reported.status == "succeeded"
    assert [detail.key for detail in reported.details] == ["doc_hash"]


# How a backup that was saved ends


ReportOf = Callable[[str, str], TaskExecutionResult]
SAVED: tuple[SavedState, ...] = ("there", "nothing", "unknown")

# What the task still found of its PDFs, what its look at them said, and the kind of the ending when
# the look at the new folder that follows says "there", "nothing" and "unknown".
#
# Some rows can not happen, because the task leaves a PDF out of its report when it is gone, and
# only then: "all" with "gone", and "some" and "none" with "there" and "unknown". They are here to
# show that what is left in the report decides alone, so that no other mix of facts is possible.
#
# One mix has no row of its own: some PDFs are gone and others could not be looked at. Then the gone
# ones stay in the report too, so it reads as "all" with "unknown", although not all are there. See
# test_a_look_that_could_not_be_finished_says_nothing_is_gone.
#
# "nothing" comes with "none, gone" when the folder was moved or emptied. In the other rows it needs
# a change in the moment between the two looks. The later look counts then.
READY, UNCOUNTED = "done", "done_uncounted"
PART, REACH, LOST = "partly_done", "save_unknown", "saved_not_found"
ENDINGS: dict[tuple[str, str], tuple[SuccessKind, SuccessKind, SuccessKind]] = {
    ("all", "there"): (READY, LOST, READY),
    ("all", "gone"): (UNCOUNTED, LOST, UNCOUNTED),  # can not happen
    ("all", "unknown"): (UNCOUNTED, LOST, UNCOUNTED),
    ("some", "there"): (PART, LOST, PART),  # can not happen
    ("some", "gone"): (PART, LOST, PART),
    ("some", "unknown"): (PART, LOST, PART),  # can not happen
    ("none", "there"): (PART, LOST, REACH),  # can not happen
    ("none", "gone"): (PART, LOST, REACH),
    ("none", "unknown"): (PART, LOST, REACH),  # can not happen
}
WORDS: dict[SuccessKind, tuple[str, list[StoryAct]]] = {
    "done": ("Your backup is ready", ["open_pdfs"]),
    "done_with_notes": ("Your backup is ready", ["open_pdfs"]),
    "done_uncounted": ("Your backup is ready", ["open_pdfs"]),
    "partly_done": ("Your backup is not complete", ["open_folder", "go_back"]),
    "save_unknown": ("Your PDFs may be there", ["open_folder", "go_back"]),
    "saved_not_found": ("Your PDFs are not where they were saved", ["go_back"]),
}


@pytest.fixture
def report_of(
    made: Callable[..., TaskExecutionResult], out_of_reach: Callable[..., Afterwards]
) -> ReportOf:
    """What the task reports. Where it never would, a report that is put together here."""

    real: dict[tuple[str, str], Afterwards] = {
        ("all", "there"): lambda folder: None,
        ("all", "unknown"): out_of_reach(),
        ("some", "gone"): lose("guide.pdf", "sheet-2.pdf"),
        ("none", "gone"): lose(),
    }

    def report(left: str, look: str) -> TaskExecutionResult:
        if (left, look) in real:
            return made(real[left, look])
        whole = made()
        documents = whole.documents[: {"all": 6, "some": 4, "none": 0}[left]]
        if look != "there":
            documents = tuple(replace(document, pages=None) for document in documents)
        return whole.model_copy(update={"documents": documents})

    return report


def ending_of(
    reported: TaskExecutionResult, saved: SavedState, **facts: object
) -> tuple[RunEnding, RunStory]:
    progress = at("Save", can_stop=False, finished=PLAN.documents, **facts)
    ending = ending_from_result(reported, progress=progress, saved=saved, stories=stories())
    return ending, ending.story


@pytest.mark.parametrize("saved", SAVED)
@pytest.mark.parametrize(("left", "look"), ENDINGS)
def test_how_a_saved_backup_ends(
    report_of: ReportOf, left: str, look: str, saved: SavedState
) -> None:
    kind = ENDINGS[left, look][SAVED.index(saved)]
    title, buttons = WORDS[kind]

    ending, story = ending_of(report_of(left, look), saved)

    assert (ending.kind, story.title, acts(story)) == (kind, title, buttons)
    assert story.first_button == buttons[0]
    assert (story.folder is None) == (kind == "saved_not_found")
    assert ending.saved == ("unknown" if kind in ("save_unknown", "saved_not_found") else "there")


@pytest.mark.parametrize("saved", SAVED)
@pytest.mark.parametrize(("left", "look"), ENDINGS)
def test_a_warning_only_changes_an_ending_that_is_ready(
    report_of: ReportOf, left: str, look: str, saved: SavedState
) -> None:
    kind = ENDINGS[left, look][SAVED.index(saved)]
    if kind in ("done", "done_uncounted"):
        kind = "done_with_notes"
    title, buttons = WORDS[kind]

    ending, story = ending_of(report_of(left, look), saved, warnings=WARNED.warnings)

    assert (ending.kind, story.title, acts(story)) == (kind, title, buttons)
    assert story.notes == (StoryText("Something was noted."),)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder that can be closed"
)
@pytest.mark.parametrize(
    ("mode", "around", "looked"),
    [
        pytest.param(0o000, False, "unknown", id="closed"),
        pytest.param(0o000, True, "unknown", id="closed further up"),
        # The names in it can be read, but not what is behind them.
        pytest.param(0o600, False, "there", id="only listed"),
    ],
)
def test_a_backup_is_ready_when_its_folder_is_closed_after_the_save(
    made: Callable[..., TaskExecutionResult],
    new_folder: Path,
    mode: int,
    around: bool,
    looked: SavedState,
) -> None:
    closed = new_folder.parent if around else new_folder
    watch = SaveWatch(new_folder)
    try:
        reported = made(lambda folder: closed.chmod(mode))
        saved = watch.after()
    finally:
        closed.chmod(0o700)

    ending, story = ending_of(reported, saved)

    assert saved == looked
    assert (ending.kind, ending.saved) == ("done_uncounted", "there")
    assert (story.title, story.sentence) == ("Your backup is ready", "6 PDFs, all checked")
    assert acts(story) == ["open_pdfs"]
    assert story.folder == new_folder
