"""What Add files says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.outcome import (
    SavedState,
    ending_from_error,
    ending_from_result,
)
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.opening.open_backup import NewestAnswer, OpenBackupSnapshot
from ethernity.app.desk.panels.add_ending import AddFilesStories, SheetsLeftStory
from ethernity.app.desk.panels.add_facts import UpdateCount
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult, RecoverySheetCreationResult
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.opened_backup import open_snapshot
from tests.support.runs import blank_pdf, button_actions

OUT = Path("/home/ada/backup-8d44f12960c1b7aa-update-03")
SECRET = "zulu marmalade 4471"
SAVED = RunProgress(can_stop=False)
QUORUM = SheetQuorum(required=2, total=3)


def snapshot(newest: int = 2, mode: UpdateMode = UpdateMode.CUMULATIVE) -> OpenBackupSnapshot:
    return open_snapshot(newest, update_mode=mode if newest else None)


def stories(
    opened: OpenBackupSnapshot | None = None,
    *,
    sheets: bool = False,
    answer: NewestAnswer = "fingerprint",
) -> AddFilesStories:
    state = AddFilesRequest(
        inputs=RecoveryInputs(passphrase=SECRET),
        input_paths=[Path("/home/ada/records/tax.pdf")],
        output_dir=OUT,
        create_recovery_sheets=sheets,
    )
    return AddFilesStories.of(state, opened or snapshot(), UpdateCount(key="update"), answer)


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
        blank_pdf(path, pages)
    return AddFilesExecutionResult(executed=update)


FAILED_SHEETS = RecoverySheetCreationResult(status="failed", error=f"no room for {SECRET}")


def test_a_first_update_is_on_top_of_the_original() -> None:
    story = stories(snapshot(0)).confirm()

    assert story.title == "Create update 01?"
    assert story.sentence.endswith("on top of the original")


@pytest.mark.parametrize(
    ("newest", "mode", "keep"),
    [
        (0, UpdateMode.CUMULATIVE, "You need both to restore"),
        (2, UpdateMode.CUMULATIVE, "01 and 02 only hold older versions"),
        (2, UpdateMode.INCREMENTAL, "You need all of them to restore"),
    ],
)
def test_retention_advice_depends_on_the_chain(
    newest: int, mode: UpdateMode, keep: str, result: AddFilesExecutionResult
) -> None:
    ending = ending_from_result(
        result, progress=SAVED, saved="there", stories=stories(snapshot(newest, mode))
    )
    step = ending.story.steps[-1]
    assert "original" in step.text and keep in step.detail
    assert {"test_pdfs", "copy_fingerprint", "open_pdfs"} <= ending.story.offered
    assert "".join(ending.story.fingerprint) == result.executed.doc_hash.hex()


def test_an_update_on_the_word_of_the_user_warns_of_a_newer_one(
    result: AddFilesExecutionResult,
) -> None:
    story = stories(answer="said_last").done("done", result, SAVED)

    (warning,) = story.notes
    assert "02 was the last" in warning.text and "can't restore both" in warning.detail
    step = story.steps[-1]
    assert "01 and 02" in step.text and "Until you are sure" in step.detail


def test_new_sheets_that_were_not_made_are_made_alone(result: AddFilesExecutionResult) -> None:
    """The update is saved, so the files must not be added a second time."""

    ending = ending_from_result(
        replace(result, recovery_sheets=FAILED_SHEETS),
        progress=SAVED,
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
    assert button_actions(story) == ["only_sheets"]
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
    ending = ending_from_result(result, progress=SAVED, saved="there", stories=stories())

    assert ending.kind == "done_uncounted"
    assert ending.story.sentence == "2 PDFs, all checked"
    assert [doc.pages for doc in result.documents] == [None, 2]


@pytest.mark.parametrize("missing", ["guide", "update_and_shards"])
def test_a_missing_update_pdf_prevents_both_retry_and_shard_only_recovery(
    result: AddFilesExecutionResult, missing: str
) -> None:
    result.executed.recovery_document_path.unlink()
    if missing == "update_and_shards":
        result.executed.qr_document_path.unlink()
        result = replace(result, recovery_sheets=FAILED_SHEETS)

    ending = ending_from_result(
        result,
        progress=SAVED,
        saved="there",
        stories=stories(sheets=missing != "guide"),
        secrets=(SECRET,),
    )
    assert ending.kind == "partly_done"
    assert button_actions(ending.story) == ["open_folder", "go_back"]
    assert not ending.task_is_over
    if missing == "guide":
        assert ending.story.reason and "recovery-guide.pdf" in ending.story.reason.text
    else:
        assert [part.state for part in ending.story.outcomes] == ["failed", "failed"]
        assert ending.detail and SECRET not in ending.detail


@pytest.mark.parametrize("saved", ["there", "unknown"])
def test_an_unconfirmed_update_cannot_be_submitted_again(saved: SavedState) -> None:
    ending = ending_from_error(OSError("no answer"), progress=SAVED, saved=saved, stories=stories())
    assert button_actions(ending.story) == ["open_folder", "go_back"]
    assert ending.story.folder == OUT
    assert (ending.story.reason is None) == (saved == "there")
    assert not ending.task_is_over


@pytest.mark.parametrize(
    ("code", "first"),
    [(issue_codes.RUNTIME_ERROR, "choose_folder"), (issue_codes.ADD_FILES_NO_CHANGES, "go_back")],
)
def test_the_first_specific_code_decides_what_to_offer(code: str, first: StoryAct) -> None:
    wrapper = AddFilesError(code=code, message="worker stopped")
    wrapper.__cause__ = CommandError(issue_codes.EXTENSION_PUBLISH_TARGET_INVALID, SECRET)

    ending = ending_from_error(
        wrapper, progress=RunProgress(), saved="nothing", stories=stories(), secrets=(SECRET,)
    )

    assert ending.story.first_button == first
    assert ending.detail and SECRET not in ending.detail


def test_the_run_says_when_the_update_is_saved_and_only_the_sheets_are_left() -> None:
    asked = stories(sheets=True)
    before = asked.running(RunProgress())
    after = asked.running(replace(SAVED, stages=("Make new shards",), stage_index=0))

    assert before.title == "Making update 03"
    assert before.hint == "esc stops and saves nothing"
    assert after.sentence == "Update 03 is saved. Its new shards come next."
    assert "nothing" not in after.hint
    assert SECRET not in repr(asked)
