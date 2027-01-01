"""What Add files says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pypdf import PdfWriter

from ethernity.app.desk.execution.endings import RunStory, StoryAct
from ethernity.app.desk.execution.outcome import (
    FailureReason,
    RunFailure,
    SavedState,
    SuccessKind,
    ending_from_error,
    ending_from_result,
)
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.opening.open_backup import LoadedVersion, NewestAnswer, OpenBackupSnapshot
from ethernity.app.desk.panels.add_ending import AddFilesStories, SheetsLeftStory
from ethernity.app.desk.panels.add_facts import UpdateCount, update_count_key
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.errors import AddFilesWorkflowError
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult, RecoverySheetCreationResult
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.file_scan import InputMeasure

OUT = Path("/home/ada/backup-8d44f12960c1b7aa-update-03")
SECRET = "zulu marmalade 4471"
STAGES = (
    "Prepare",
    "Create and check PDFs",
    "Read them back",
    "Save update",
    "Make new shards",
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
    state = AddFilesRequest(
        input_paths=[Path("/home/ada/records/tax.pdf")],
        output_dir=OUT,
        passphrase=SECRET,
        create_recovery_sheets=sheets,
    )
    count = UpdateCount(
        key=update_count_key(state),
        measure=InputMeasure(files=8, bytes=59_800, problem=None, complete=True),
        plan=PagePlan(
            documents=(DocumentPages(kind="backup", pages=5), DocumentPages(kind="guide", pages=2)),
            exact=True,
        ),
    )
    return AddFilesStories.of(state, opened or snapshot(), count, answer)


def at(stage: str | None, **facts: object) -> RunProgress:
    """The moment at which ``stage`` runs."""

    index = STAGES.index(stage) if stage is not None else -1
    return RunProgress(stages=STAGES, stage_index=index, **facts)


@pytest.fixture
def result(tmp_path: Path) -> AddFilesExecutionResult:
    update = PublishedExtensionResult(
        index=3,
        doc_id=bytes.fromhex("8d44f12960c1b7aa"),
        doc_hash=bytes.fromhex("1f2c" * 16),
        final_dir=tmp_path,
        qr_document_path=tmp_path / "backup.pdf",
        recovery_document_path=tmp_path / "recovery-guide.pdf",
    )
    for path, pages in ((update.qr_document_path, 5), (update.recovery_document_path, 2)):
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(width=100, height=100)
        writer.write(path)
    return AddFilesExecutionResult(executed=update)


FAILED_SHEETS = RecoverySheetCreationResult(status="failed", error=f"no room for {SECRET}")


def failure(
    reason: FailureReason = "other",
    saved: SavedState = "nothing",
    *,
    code: str = issue_codes.RUNTIME_ERROR,
    stage: str | None = "Prepare",
    **facts: object,
) -> RunFailure:
    return RunFailure(reason=reason, saved=saved, stage=stage, code=code, **facts)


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


def test_a_finished_update_says_what_to_do_with_the_pages(result: AddFilesExecutionResult) -> None:
    story = stories().done("done", result, at("Save update"))

    assert story.title == "Update 03 is ready"
    assert story.sentence == "2 PDFs, 7 pages, all checked"
    assert acts(story) == ["open_pdfs"]
    assert {"open_pdfs", "test_pdfs", "copy_fingerprint"} <= story.offered
    assert words(story)[-1] == ("Keep it with the original", "01 and 02 only hold older versions")
    assert story.notes == ()
    assert story.fingerprint == ("1f2c",) * 16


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
    newest: int, mode: UpdateMode, keep: tuple[str, str], result: AddFilesExecutionResult
) -> None:
    story = stories(snapshot(newest, mode)).done("done", result, at("Save update"))

    assert words(story)[-1] == keep


def test_an_update_on_the_word_of_the_user_warns_of_a_newer_one(
    result: AddFilesExecutionResult,
) -> None:
    story = stories(answer="said_last").done("done", result, at("Save update"))

    assert [(note.text, note.detail) for note in story.notes] == [
        (
            "Made on your word that 02 was the last update",
            "If an update 03 turns up, you can't restore both together.",
        )
    ]
    assert words(story)[-1] == ("Keep it with 01 and 02", "Until you are sure 02 was the last")


def test_new_sheets_that_were_not_made_are_made_alone(result: AddFilesExecutionResult) -> None:
    """The update is saved, so the files must not be added a second time."""

    ending = ending_from_result(
        replace(result, recovery_sheets=FAILED_SHEETS),
        progress=at("Make new shards", can_stop=False),
        saved="there",
        stories=stories(sheets=True),
        secrets=(SECRET,),
    )
    story = ending.story

    assert ending.kind == "partly_done"
    assert story.title == "Update 03 is saved, but its new shards were not made"
    assert [(part.text, part.detail, part.state) for part in story.outcomes] == [
        ("Update 03", "2 PDFs, 7 pages", "done"),
        ("3 new shards", "not made", "failed"),
    ]
    assert acts(story) == ["only_sheets"]
    assert story.hint.startswith("Don't add the files again.")
    assert ending.task_is_over
    # How many sheets to make goes along, as the task is emptied by now.
    assert isinstance(story, SheetsLeftStory)
    assert story.sheets == QUORUM
    assert story.error == ""
    assert ending.detail is not None
    assert "left out" in ending.detail
    assert SECRET not in ending.detail


def test_a_pdf_that_cannot_be_counted_leaves_out_the_page_total(
    result: AddFilesExecutionResult,
) -> None:
    result.executed.qr_document_path.write_bytes(b"")
    ending = ending_from_result(
        result, progress=at("Save update"), saved="there", stories=stories()
    )

    assert ending.kind == "done_uncounted"
    assert ending.story.sentence == "2 PDFs, all checked"
    assert [doc.pages for doc in result.documents] == [None, 2]


def test_a_pdf_that_is_missing_is_looked_for_first(result: AddFilesExecutionResult) -> None:
    result.executed.recovery_document_path.unlink()
    story = stories().done("partly_done", result, at("Save update"))

    assert story.title == "Update 03 is not complete"
    assert story.reason is not None
    assert story.reason.text == "recovery-guide.pdf is missing."
    assert acts(story) == ["open_folder", "go_back"]


def test_new_sheets_are_not_offered_when_the_update_is_not_complete_either(
    result: AddFilesExecutionResult,
) -> None:
    for path in result.output_paths:
        path.unlink()
    lost = replace(result, recovery_sheets=FAILED_SHEETS)
    story = stories(sheets=True).done("partly_done", lost, at("Make new shards"))

    assert [part.state for part in story.outcomes] == ["failed", "failed"]
    assert story.error == f"Not created: no room for {SECRET}"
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
    kind: SuccessKind, sheets: bool, result: AddFilesExecutionResult
) -> None:
    if kind == "partly_done":
        if sheets:
            result = replace(result, recovery_sheets=FAILED_SHEETS)
        else:
            result.executed.recovery_document_path.unlink()
    story = stories(sheets=sheets).done(kind, result, at("Save update"))

    assert not {"try_again", "start_again"} & story.offered
    assert story.buttons
    assert story.first_button == story.buttons[0].act
    if kind in ("save_unknown", "saved_not_found"):
        # Without it the app would empty the task, although nobody saw the update.
        assert acts(story) == (
            ["go_back"] if kind == "saved_not_found" else ["open_folder", "go_back"]
        )
        assert story.buttons[-1].label == "Back to the files"
    assert (story.folder is None) == (kind == "saved_not_found")


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_a_save_that_was_not_confirmed_is_looked_at_first(saved: SavedState) -> None:
    story = stories().failed(failure(saved=saved, stage="Save update"), at("Save update"))

    assert acts(story) == ["open_folder", "go_back"]
    assert story.folder == OUT
    assert ("may be" in story.title) == (saved == "unknown")
    assert (story.reason is None) == (saved == "there")
    assert [step.text for step in story.steps if step.state == "failed"] == ["Save update"]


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


@pytest.mark.parametrize(
    ("code", "first"),
    [(issue_codes.RUNTIME_ERROR, "choose_folder"), (issue_codes.ADD_FILES_NO_CHANGES, "go_back")],
)
def test_the_first_specific_code_decides_what_to_offer(code: str, first: StoryAct) -> None:
    wrapper = AddFilesWorkflowError(code=code, message="worker stopped")
    wrapper.__cause__ = CommandError(issue_codes.EXTENSION_PUBLISH_TARGET_INVALID, SECRET)

    ending = ending_from_error(
        wrapper, progress=at("Prepare"), saved="nothing", stories=stories(), secrets=(SECRET,)
    )

    assert ending.story.first_button == first
    assert ending.detail and SECRET not in ending.detail


def test_a_backup_pdf_that_cannot_be_read_back_leads_to_larger_codes() -> None:
    broken = failure("document_unreadable", document="backup", stage="Create and check PDFs")
    story = stories().failed(broken, at("Create and check PDFs", document="backup"))

    assert acts(story) == ["larger_codes", "try_again"]


def test_a_file_is_named_as_it_stands_in_the_list() -> None:
    gone = failure("file_missing", path=Path("/home/ada/records/tax.pdf"))
    story = stories().failed(gone, at("Prepare"))

    assert story.reason is not None
    assert story.reason.text == "tax.pdf is no longer there."


def test_stopping_keeps_the_update_folder_and_pdf_count() -> None:
    progress = at("Create and check PDFs", pdfs=2).as_stopping()
    story = stories().running(progress)

    assert (story.title, story.folder) == ("Stopping", OUT)
    assert [(item.text, item.detail) for item in story.outcomes] == [("0", "of 2 PDFs")]
    assert story.steps[1].state == "waiting"
    assert story.first_button is None


def test_a_stopped_run_can_start_again() -> None:
    story = stories().stopped(at("Create and check PDFs"))

    assert acts(story) == ["go_back", "start_again"]
    assert story.outcomes[0].text == "Nothing was saved"


def test_the_run_says_when_the_update_is_saved_and_only_the_sheets_are_left() -> None:
    asked = stories(sheets=True)
    before = asked.running(at("Create and check PDFs"))
    after = asked.running(at("Make new shards", can_stop=False))

    assert before.title == "Making update 03"
    assert before.hint == "esc stops and saves nothing"
    assert after.sentence == "Update 03 is saved. Its new shards come next."
    assert "nothing" not in after.hint


def test_the_words_never_hold_the_passphrase() -> None:
    assert SECRET not in repr(stories(sheets=True))
