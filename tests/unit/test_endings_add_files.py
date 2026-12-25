"""What Add files says before, during and after its run."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.core.failures import FailureInfo
from ethernity.formats.extension_mode import UpdateMode
from ethernity.tasks.add_files import AddFilesTaskState, UpdateCount, update_count_key
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.endings import RunStory, StoryAct
from ethernity.tasks.endings.add_files import AddFilesStories, SheetsLeftStory
from ethernity.tasks.file_scan import InputMeasure
from ethernity.tasks.models import CreatedDocument, TaskExecutionResult, TaskResultDetail
from ethernity.tasks.open_backup import LoadedVersion, NewestAnswer, OpenBackupSnapshot
from ethernity.tasks.page_plan import DocumentPages, PagePlan
from ethernity.tasks.run_ending import (
    FailureReason,
    RunFailure,
    SavedState,
    SuccessKind,
    ending_from_result,
)
from ethernity.tasks.run_progress import RunProgress, StageProgress
from ethernity.workflows.shared import issue_codes

OUT = Path("/home/ada/backup-8d44f12960c1b7aa-update-03")
SECRET = "zulu marmalade 4471"
STAGES = (
    "Prepare",
    "Create and check PDFs",
    "Read them back",
    "Save update",
    "Make new sheets",
)
QUORUM = SheetQuorum(required=2, total=3)


def snapshot(newest: int = 2, mode: UpdateMode = UpdateMode.CUMULATIVE) -> OpenBackupSnapshot:
    return OpenBackupSnapshot(
        phase="open",
        form="folder",
        signatures="verified",
        newest_works=True,
        update_mode=mode if newest else None,
        versions=tuple(
            LoadedVersion(
                index=index,
                name=f"update {index:02}" if index else "original",
                state="usable",
                fingerprint=f"{index:064x}",
                is_newest=index == newest,
            )
            for index in range(newest + 1)
        ),
    )


def stories(
    opened: OpenBackupSnapshot | None = None,
    *,
    sheets: bool = False,
    answer: NewestAnswer = "fingerprint",
) -> AddFilesStories:
    state = AddFilesTaskState(
        input_paths=[Path("/home/ada/records/tax.pdf")],
        output_dir=OUT,
        passphrase=SECRET,
        create_recovery_sheets=sheets,
    )
    count = UpdateCount(
        key=update_count_key(state),
        measure=InputMeasure(files=8, bytes=59_800, hidden_files=0, problem=None, complete=True),
        plan=PagePlan(
            documents=(DocumentPages(kind="backup", pages=5), DocumentPages(kind="guide", pages=2)),
            exact=True,
        ),
    )
    return AddFilesStories.of(state, opened or snapshot(), count, answer)


def at(stage: str | None, **facts: object) -> RunProgress:
    """The moment at which ``stage`` runs."""

    place = STAGES.index(stage) if stage is not None else -1
    states = ("done" if n < place else "running" if n == place else "waiting" for n in range(5))
    pairs = zip(STAGES, states, strict=True)
    return RunProgress(stages=tuple(StageProgress(*pair) for pair in pairs), **facts)


def result(*, there: int = 2, sheets_failed: bool = False) -> TaskExecutionResult:
    paths = (OUT / "backup.pdf", OUT / "recovery-guide.pdf")
    made = (
        CreatedDocument(path=paths[0], kind="backup", pages=5),
        CreatedDocument(path=paths[1], kind="guide", pages=2),
    )
    details = [TaskResultDetail(key="doc_hash", label="Fingerprint", value="1f2c" * 16)]
    if sheets_failed:
        failed = TaskResultDetail(
            key="recovery_sheets", label="Sheets", value=f"Not created: no room for {SECRET}"
        )
        details.append(failed)
    return TaskExecutionResult(
        status="partially_succeeded" if sheets_failed else "succeeded",
        message="Added files as backup update 03.",
        output_paths=paths,
        documents=made[:there],
        details=tuple(details),
    )


def failure(
    reason: FailureReason = "other",
    saved: SavedState = "nothing",
    *,
    code: str = issue_codes.RUNTIME_ERROR,
    stage: str | None = "Prepare",
    **facts: object,
) -> RunFailure:
    return RunFailure(reason=reason, saved=saved, stage=stage, info=FailureInfo(code=code), **facts)


def acts(story: RunStory) -> list[StoryAct]:
    return [button.act for button in story.buttons]


def words(story: RunStory) -> list[tuple[str, str]]:
    return [(step.text, step.detail) for step in story.steps]


def test_the_last_look_says_what_goes_in_and_what_changes() -> None:
    story = stories().confirm()

    assert story.title == "Create update 03?"
    assert story.sentence == "8 files, 59.8 KB, on top of update 02"
    assert [(part.text, part.detail) for part in story.outcomes] == [("2 PDFs", "7 pages")]
    assert [(note.text, note.detail) for note in story.notes] == [
        ("Once printed, update 03 is the newest.", "Always load it before the next update.")
    ]
    assert [button.label for button in story.buttons] == ["Create 2 PDFs", "Go back"]
    assert story.folder == OUT


def test_a_first_update_is_on_top_of_the_original() -> None:
    story = stories(snapshot(0)).confirm()

    assert story.title == "Create update 01?"
    assert story.sentence.endswith("on top of the original")


def test_a_finished_update_says_what_to_do_with_the_pages() -> None:
    story = stories().done("done", result(), at("Save update"))

    assert story.title == "Update 03 is ready"
    assert story.sentence == "2 PDFs, 7 pages, all checked"
    assert acts(story) == ["open_pdfs"]
    assert {"open_pdfs", "test_pdfs", "copy_fingerprint"} <= story.offered
    assert words(story)[-1] == ("Keep it with the original", "01 and 02 only hold older versions")
    assert story.notes == ()
    assert "".join(story.fingerprint) == "1f2c" * 16


@pytest.mark.parametrize(
    ("newest", "mode", "keep"),
    [
        (0, UpdateMode.CUMULATIVE, ("Keep it with the original", "You need both to restore")),
        (
            1,
            UpdateMode.CUMULATIVE,
            ("Keep it with the original", "01 only holds an older version"),
        ),
        (
            4,
            UpdateMode.CUMULATIVE,
            ("Keep it with the original", "01 to 04 only hold older versions"),
        ),
        (
            2,
            UpdateMode.INCREMENTAL,
            ("Keep it with the original, 01 and 02", "You need all of them to restore"),
        ),
    ],
)
def test_older_updates_can_only_go_when_the_new_one_has_everything(
    newest: int, mode: UpdateMode, keep: tuple[str, str]
) -> None:
    story = stories(snapshot(newest, mode)).done("done", result(), at("Save update"))

    assert words(story)[-1] == keep


def test_an_update_on_the_word_of_the_user_warns_of_a_newer_one() -> None:
    story = stories(answer="said_last").done("done", result(), at("Save update"))

    assert [(note.text, note.detail) for note in story.notes] == [
        (
            "Made on your word that 02 was the last update",
            "If an update 03 turns up, you can't restore both together.",
        )
    ]
    assert words(story)[-1] == ("Keep it with 01 and 02", "Until you are sure 02 was the last")


def test_new_sheets_that_were_not_made_are_made_alone() -> None:
    """The update is saved, so the files must not be added a second time."""

    ending = ending_from_result(
        result(sheets_failed=True),
        progress=at("Make new sheets", can_stop=False),
        saved="there",
        stories=stories(sheets=True),
        secrets=(SECRET,),
    )
    story = ending.story

    assert ending.kind == "partly_done"
    assert story.title == "Update 03 is saved, but its new sheets were not made"
    assert [(part.text, part.detail, part.state) for part in story.outcomes] == [
        ("Update 03", "2 PDFs, 7 pages", "done"),
        ("3 new sheets", "not made", "failed"),
    ]
    assert acts(story) == ["only_sheets"]
    assert story.hint.startswith("Don't add the files again.")
    assert ending.task_is_over
    # How many sheets to make goes along, as the task is emptied by now.
    assert isinstance(story, SheetsLeftStory)
    assert story.sheets == QUORUM
    assert ending.detail is not None
    assert SECRET not in ending.detail


def test_a_pdf_that_is_missing_is_looked_for_first() -> None:
    story = stories().done("partly_done", result(there=1), at("Save update"))

    assert story.title == "Update 03 is not complete"
    assert story.reason is not None
    assert story.reason.text == "recovery-guide.pdf is missing."
    assert acts(story) == ["open_folder", "go_back"]


def test_new_sheets_are_not_offered_when_the_update_is_not_complete_either() -> None:
    lost = result(there=0, sheets_failed=True)
    story = stories(sheets=True).done("partly_done", lost, at("Make new sheets"))

    assert [part.state for part in story.outcomes] == ["failed", "failed"]
    assert acts(story) == ["open_folder", "go_back"]


KINDS: tuple[SuccessKind, ...] = (
    "done",
    "done_with_notes",
    "done_uncounted",
    "partly_done",
    "save_unknown",
    "saved_not_found",
)


@pytest.mark.parametrize("sheets", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_nothing_that_may_be_saved_is_offered_a_second_time(
    kind: SuccessKind, sheets: bool
) -> None:
    there = 1 if kind == "partly_done" and not sheets else 2
    made = result(there=there, sheets_failed=kind == "partly_done" and sheets)
    story = stories(sheets=sheets).done(kind, made, at("Save update"))

    assert not {"try_again", "start_again"} & story.offered
    assert story.buttons
    assert story.first_button == story.buttons[0].act
    if kind in ("save_unknown", "saved_not_found"):
        # Without it the app would empty the task, although nobody saw the update.
        assert "go_back" in story.offered
    assert (story.folder is None) == (kind == "saved_not_found")


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_a_save_that_was_not_confirmed_is_looked_at_first(saved: SavedState) -> None:
    story = stories().failed(failure(saved=saved, stage="Save update"), at("Save update"))

    assert acts(story) == ["open_folder", "go_back"]
    assert story.folder == OUT
    assert ("may be" in story.title) == (saved == "unknown")


@pytest.mark.parametrize(
    ("reason", "code", "first"),
    [
        ("file_missing", issue_codes.NOT_FOUND, "go_back"),
        ("file_refused", issue_codes.RUNTIME_ERROR, "go_back"),
        ("file_unreadable", issue_codes.RUNTIME_ERROR, "go_back"),
        ("not_ready", issue_codes.RUNTIME_ERROR, "go_back"),
        ("disk_full", issue_codes.RUNTIME_ERROR, "choose_folder"),
        ("place_refused", issue_codes.RUNTIME_ERROR, "choose_folder"),
        ("place_gone", issue_codes.RUNTIME_ERROR, "choose_folder"),
        ("other", issue_codes.EXTENSION_PUBLISH_TARGET_INVALID, "choose_folder"),
        ("other", issue_codes.ADD_FILES_NO_CHANGES, "go_back"),
        ("other", issue_codes.EXTENSION_TOO_LARGE, "go_back"),
        ("other", issue_codes.RUNTIME_ERROR, "try_again"),
    ],
)
def test_every_failure_has_a_reason_and_a_way_on(
    reason: FailureReason, code: str, first: StoryAct
) -> None:
    story = stories().failed(failure(reason, code=code), at("Prepare"))

    assert story.title == "Update 03 was not made"
    assert story.reason is not None
    assert story.reason.text
    assert story.first_button == first
    assert len(story.buttons) == 2
    assert story.outcomes[0].text == "Nothing was saved"


def test_a_backup_pdf_that_cannot_be_read_back_leads_to_larger_codes() -> None:
    broken = failure("document_unreadable", document="backup", stage="Create and check PDFs")
    story = stories().failed(broken, at("Create and check PDFs", document="backup"))

    assert acts(story) == ["larger_codes", "try_again"]


def test_a_file_is_named_as_it_stands_in_the_list() -> None:
    gone = failure("file_missing", path=Path("/home/ada/records/tax.pdf"))
    story = stories().failed(gone, at("Prepare"))

    assert story.reason is not None
    assert story.reason.text == "tax.pdf is no longer there."


def test_a_stopped_run_can_start_again() -> None:
    story = stories().stopped(at("Create and check PDFs"))

    assert acts(story) == ["go_back", "start_again"]
    assert story.outcomes[0].text == "Nothing was saved"


def test_the_run_says_when_the_update_is_saved_and_only_the_sheets_are_left() -> None:
    asked = stories(sheets=True)
    before = asked.running(at("Create and check PDFs"))
    after = asked.running(at("Make new sheets", can_stop=False))

    assert before.title == "Making update 03"
    assert before.hint == "esc stops and saves nothing"
    assert after.sentence == "Update 03 is saved. Its new sheets come next."
    assert "nothing" not in after.hint


def test_the_words_never_hold_the_passphrase() -> None:
    assert SECRET not in repr(stories(sheets=True))
