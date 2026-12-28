"""What Replace sheets says before, during and after its run."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import get_args

import pytest

from ethernity.core.failures import FailureInfo
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.endings import RunStory, StoryText
from ethernity.tasks.endings.replace import ReplaceStories
from ethernity.tasks.models import CreatedDocument, TaskExecutionResult
from ethernity.tasks.replace_recovery_docs import (
    NewSheets,
    ReplaceRecoveryDocsTaskState,
    SheetSet,
)
from ethernity.tasks.run_ending import FailureReason, RunFailure, SavedState, SuccessKind
from ethernity.tasks.run_progress import RunProgress, StageProgress

FOLDER = Path("/home/ada/paper/replacement-recovery-docs")
PAGE = Path("/home/ada/paper/backup/page-1.png")
STATE = ReplaceRecoveryDocsTaskState(source_paths=[PAGE], output_dir=FOLDER)
NEW = ReplaceStories.of(STATE, NewSheets(SheetSet.new(2, 3)), pages=3, backup_id="8d44f12960c1b7aa")
AGAIN = replace(NEW, sheets=NewSheets(SheetSet(SheetQuorum(2, 3), (3,), again=True)), pages=1)
SAVING = RunProgress(
    stages=(
        StageProgress("Read backup", "done"),
        StageProgress("Prepare shards", "done"),
        StageProgress("Create and check shards", "done"),
        StageProgress("Save", "running"),
    ),
    pdfs=3,
)
RESULT = TaskExecutionResult(
    status="succeeded",
    message="made",
    documents=tuple(
        CreatedDocument(path=FOLDER / f"shard-{number}.pdf", kind="sheet", pages=1)
        for number in (1, 2, 3)
    ),
)
GOOD: tuple[SuccessKind, ...] = ("done", "done_with_notes", "done_uncounted")


def failed(reason: FailureReason, *, saved: SavedState = "nothing", **more: str | Path) -> RunStory:
    failure = RunFailure(reason=reason, saved=saved, stage="Save", info=FailureInfo(code="X"))
    return NEW.failed(replace(failure, **more), SAVING)


def acts(story: RunStory) -> list[str]:
    return [button.act for button in story.buttons]


def test_the_last_look_says_that_the_old_sheets_keep_working() -> None:
    story = NEW.confirm()
    assert (story.title, story.sentence) == ("Create 3 new shards?", "for backup 8d44f129")
    assert story.outcomes == (StoryText("3 PDFs", "3 pages"),)
    assert story.notes == (
        StoryText("Enough of the old shards still open it.", "Old and new shards don't mix."),
    )
    assert [button.label for button in story.buttons] == ["Create 3 pages", "Go back"]
    assert (story.first_button, story.folder) == ("create", FOLDER)


def test_a_sheet_that_is_printed_again_works_with_the_others() -> None:
    story = AGAIN.confirm()
    assert story.title == "Print shard 3 again?"
    assert story.notes == (StoryText("It works with the shards you have left."),)
    assert story.buttons[0].label == "Create 1 page"


@pytest.mark.parametrize(
    ("sheets", "title"),
    [
        (NewSheets(None, SheetSet.new(2, 3)), "Create 3 signing-key shards?"),
        (NewSheets(SheetSet.new(2, 3), SheetSet.new(1, 2)), "Create 5 new shards?"),
        (
            NewSheets(None, SheetSet(SheetQuorum(2, 3), (1,), again=True)),
            "Print signing-key shard 1 again?",
        ),
        (NewSheets(SheetSet(SheetQuorum(2, 5), (3, 5), again=True)), "Print 2 old shards again?"),
    ],
)
def test_the_question_names_what_is_printed(sheets: NewSheets, title: str) -> None:
    assert replace(NEW, sheets=sheets).confirm().title == title


def test_the_run_says_until_when_it_can_be_stopped() -> None:
    assert "saves nothing" in NEW.running(replace(SAVING, can_stop=True)).hint
    assert "can't be stopped" in NEW.running(replace(SAVING, can_stop=False)).hint
    assert NEW.running(SAVING.as_stopping()).title == "Stopping"


def test_a_stopped_run_saved_nothing_and_can_start_again() -> None:
    story = NEW.stopped(SAVING)
    assert story.outcomes[0].text == "Nothing was saved"
    assert acts(story) == ["go_back", "start_again"]


@pytest.mark.parametrize("kind", GOOD)
def test_new_sheets_are_printed_tested_and_kept_apart(kind: SuccessKind) -> None:
    story = NEW.done(kind, RESULT, SAVING)
    assert story.title == "Your new shards are ready"
    assert story.sentence == "3 PDFs, 3 pages, all checked"
    assert (story.first_button, acts(story)) == ("open_pdfs", ["open_pdfs"])
    assert story.folder == FOLDER
    words = " ".join(f"{step.text} {step.detail}" for step in story.steps)
    assert "100%" in words
    assert "Restore with scans of 2 of them" in words
    assert "They don't mix with the old ones" in words


def test_a_sheet_that_was_printed_again_goes_back_to_the_others() -> None:
    story = AGAIN.done("done", RESULT, SAVING)
    assert story.title == "Your shard is ready"
    assert "It belongs to the shards you have left" in [step.detail for step in story.steps]


@pytest.mark.parametrize("kind", sorted(set(get_args(SuccessKind)) - set(GOOD)))
def test_sheets_that_are_not_all_seen_keep_the_task_and_say_why(kind: SuccessKind) -> None:
    result = RESULT.model_copy(update={"documents": RESULT.documents[:1]})
    story = NEW.done(kind, result, SAVING)
    assert story.reason is not None
    assert "go_back" in acts(story)
    assert story.first_button == acts(story)[0]


@pytest.mark.parametrize(
    ("reason", "saved"),
    (
        *((reason, "nothing") for reason in get_args(FailureReason)),
        ("other", "unknown"),
        ("other", "there"),
    ),
)
def test_every_failure_has_a_reason_and_a_way_on(reason: FailureReason, saved: SavedState) -> None:
    story = failed(reason, saved=saved)
    assert story.reason is not None or saved == "there"
    assert story.first_button == acts(story)[0]
    assert len(acts(story)) == 2
    if saved != "nothing":
        assert acts(story) == ["open_folder", "go_back"]
        assert story.folder == FOLDER


def test_a_folder_that_refuses_the_sheets_leads_to_another_one() -> None:
    story = failed("place_refused")
    assert story.title == "Your new shards were not made"
    assert story.sentence == "It failed at 'Save'"
    assert [button.label for button in story.buttons] == ["Choose another folder", "Try again"]


def test_a_page_that_is_gone_is_named() -> None:
    assert NEW.marked == (PAGE,)
    story = failed("file_missing", path=PAGE)
    assert story.reason is not None
    assert story.reason.text == "page-1.png is gone."
    assert story.first_button == "go_back"
