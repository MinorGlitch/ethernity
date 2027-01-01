"""What Replace sheets says before, during and after its run."""

from __future__ import annotations

import errno
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.execution.outcome import ending_from_error, ending_from_result
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.panels.replace_ending import ReplaceStories
from ethernity.app.desk.panels.replace_facts import NewSheets, SheetSet
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import ReplacementResult
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.render.errors import RenderValidationError
from tests.support.runs import blank_pdf, button_actions

FOLDER = Path("/home/ada/paper/replacement-recovery-docs")
PAGE = Path("/home/ada/paper/backup/page-1.png")
STATE = ReplacementRecoveryRequest(inputs=RecoveryInputs(source_paths=[PAGE]), output_dir=FOLDER)
NEW = ReplaceStories.of(STATE, NewSheets(SheetSet.new(2, 3)), pages=3, backup_id="8d44f12960c1b7aa")
AGAIN = replace(NEW, sheets=NewSheets(SheetSet(SheetQuorum(2, 3), (3,), again=True)), pages=1)
SAVING = RunProgress(can_stop=False)


@pytest.fixture
def result(tmp_path: Path) -> ReplacementResult:
    paths = tuple(tmp_path / f"shard-{number}.pdf" for number in (1, 2, 3))
    for path in paths:
        blank_pdf(path, 1)
    return ReplacementResult(
        doc_id=bytes.fromhex(NEW.backup_id),
        doc_hash=bytes.fromhex("1f2c" * 16),
        output_dir=tmp_path,
        shard_paths=paths,
        signing_key_shard_paths=(),
        signing_key_source="embedded signing seed",
    )


def test_the_review_identifies_a_signing_key_reprint() -> None:
    signing = SheetSet(SheetQuorum(2, 3), (3,), again=True)
    story = replace(NEW, sheets=NewSheets(None, signing)).confirm()
    assert "signing-key shard 3" in story.title


def test_new_sheets_are_printed_tested_and_kept_apart(result: ReplacementResult) -> None:
    review = NEW.confirm()
    assert "8d44f129" in review.sentence
    assert "old shards still open" in review.notes[0].text
    assert "don't mix" in review.notes[0].detail
    story = ending_from_result(result, progress=SAVING, saved="there", stories=NEW).story
    assert story.title == "Your new shards are ready"
    assert story.sentence == "3 PDFs, 3 pages, all checked"
    assert (story.first_button, button_actions(story)) == ("open_pdfs", ["open_pdfs"])
    assert story.folder == FOLDER
    words = " ".join(f"{step.text} {step.detail}" for step in story.steps)
    assert "100%" in words
    assert "Restore with scans of 2 of them" in words
    assert "They don't mix with the old ones" in words


def test_a_sheet_that_was_printed_again_goes_back_to_the_others(result: ReplacementResult) -> None:
    printed = replace(result, shard_paths=result.shard_paths[2:])
    assert "shard 3 again" in AGAIN.confirm().title
    story = ending_from_result(printed, progress=SAVING, saved="there", stories=AGAIN).story
    assert story.sentence == "1 PDF, 1 page, all checked"
    assert story.title == "Your shard is ready"
    assert "It belongs to the shards you have left" in [step.detail for step in story.steps]


def test_a_partial_shard_set_cannot_be_treated_as_complete(result: ReplacementResult) -> None:
    for path in result.output_paths[1:]:
        path.unlink()
    ending = ending_from_result(result, progress=SAVING, saved="there", stories=NEW)
    assert ending.kind == "partly_done"
    assert not ending.task_is_over
    assert ending.story.reason and "1 of 3" in ending.story.reason.text
    assert button_actions(ending.story) == ["open_folder", "go_back"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (FileNotFoundError(errno.ENOENT, "gone", str(PAGE)), PAGE.name),
        (RenderValidationError("unreadable"), "new shard can't be read back"),
    ],
)
def test_missing_input_or_failed_readback_offer_a_change_before_retry(
    error: Exception, reason: str
) -> None:
    ending = ending_from_error(error, progress=RunProgress(), saved="nothing", stories=NEW)
    assert ending.story.reason and reason in ending.story.reason.text
    assert button_actions(ending.story) == ["go_back", "try_again"]


def test_an_interrupted_save_offers_to_inspect_the_shards() -> None:
    ending = ending_from_error(OSError("lost drive"), progress=SAVING, saved="unknown", stories=NEW)
    assert button_actions(ending.story) == ["open_folder", "go_back"]
    assert ending.story.folder == FOLDER and ending.story.reason
