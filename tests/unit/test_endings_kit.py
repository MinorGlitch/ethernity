"""What Recovery kit says before, during and after its run."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import get_args

import pytest

from ethernity.core.failures import FailureInfo
from ethernity.tasks.endings import RunStory, StoryText
from ethernity.tasks.endings.kit import KitStories
from ethernity.tasks.models import CreatedDocument, TaskExecutionResult
from ethernity.tasks.run_ending import FailureReason, RunFailure, SavedState, SuccessKind
from ethernity.tasks.run_progress import RunProgress, StageProgress

FILE = Path("/home/ada/paper/recovery_kit_qr.pdf")
NEW = KitStories(folder=FILE, pages=5, replaces=False, own_density=False)
OVER = replace(NEW, replaces=True)
REASONS = tuple(
    reason for reason in get_args(FailureReason) if reason not in ("file_refused", "file_missing")
)
SAVING = RunProgress(
    stages=(
        StageProgress("Prepare", "done"),
        StageProgress("Create PDF", "done"),
        StageProgress("Check document", "done"),
        StageProgress("Save", "running"),
    ),
    pdfs=1,
)
RESULT = TaskExecutionResult(
    status="succeeded",
    message="made",
    output_paths=(FILE,),
    documents=(CreatedDocument(path=FILE, kind="kit", pages=5),),
)


def failed(
    reason: FailureReason, *, saved: SavedState = "nothing", stories: KitStories = NEW, **more: str
) -> RunStory:
    failure = RunFailure(reason=reason, saved=saved, stage="Save", info=FailureInfo(code="X"))
    return stories.failed(replace(failure, **more), SAVING)


def acts(story: RunStory) -> list[str]:
    return [button.act for button in story.buttons]


def test_a_new_kit_is_created_with_the_first_button() -> None:
    story = NEW.confirm()
    assert story.title == "Create this kit?"
    assert story.outcomes == (StoryText("1 PDF", "5 pages"),)
    assert [(button.act, button.label) for button in story.buttons] == [
        ("create", "Create 5 pages"),
        ("go_back", "Go back"),
    ]
    assert (story.first_button, story.risky, story.notes) == ("create", False, ())
    assert story.place == "file"
    assert story.place_words == (f"{FILE.parent}{os.sep}", FILE.name)


def test_replacing_a_file_is_asked_and_going_back_comes_first() -> None:
    story = OVER.confirm()
    assert story.title == "Replace the file that is here?"
    assert story.sentence == "recovery_kit_qr.pdf already exists"
    assert story.notes == (StoryText("The old file will be gone."),)
    assert [(button.act, button.label) for button in story.buttons] == [
        ("create", "Replace it"),
        ("go_back", "Go back"),
    ]
    assert (story.first_button, story.risky) == ("go_back", True)


def test_the_run_says_until_when_it_can_be_stopped() -> None:
    assert "saves nothing" in NEW.running(replace(SAVING, can_stop=True)).hint
    assert "can't be stopped" in NEW.running(replace(SAVING, can_stop=False)).hint
    assert NEW.running(SAVING.as_stopping()).title == "Stopping"


def test_a_stopped_kit_can_be_started_again() -> None:
    story = OVER.stopped(SAVING)
    assert story.outcomes == (
        StoryText("Nothing was saved", "The file that was here is unchanged."),
    )
    assert acts(story) == ["go_back", "start_again"]


def test_a_finished_kit_says_how_to_keep_it() -> None:
    story = NEW.done("done", RESULT, SAVING)
    assert (story.title, story.sentence) == ("Your kit is ready", "1 PDF, 5 pages, checked")
    assert (story.folder, story.place) == (FILE, "file")
    assert acts(story) == ["open_pdfs"]
    words = " ".join(f"{step.text} {step.detail}" for step in story.steps)
    assert "100%" in words
    assert "Scan it once and see that it opens" in words
    assert "You still need your backup documents" in words


def test_pages_that_were_not_counted_are_left_out() -> None:
    result = RESULT.model_copy(
        update={"documents": (CreatedDocument(path=FILE, kind="kit", pages=None),)}
    )
    assert NEW.done("done_uncounted", result, SAVING).sentence == "1 PDF, checked"


@pytest.mark.parametrize("kind", ("partly_done", "save_unknown", "saved_not_found"))
def test_a_kit_that_is_not_seen_after_saving_keeps_the_task(kind: SuccessKind) -> None:
    story = NEW.done(kind, RESULT.model_copy(update={"documents": ()}), SAVING)
    assert story.reason is not None
    assert "go_back" in acts(story)


@pytest.mark.parametrize(
    "story",
    (
        failed("other", saved="there"),
        failed("other", saved="unknown"),
        NEW.done("save_unknown", RESULT, SAVING),
    ),
    ids=("there", "unknown", "save_unknown"),
)
def test_a_kit_that_may_be_there_is_looked_for_in_its_folder(story: RunStory) -> None:
    assert (story.first_button, story.buttons[0].label) == ("open_folder", "Open the folder")
    assert story.folder == FILE


@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("saved", ("nothing", "there", "unknown"))
@pytest.mark.parametrize("stories", (NEW, OVER, replace(OVER, own_density=True)))
def test_every_failure_has_a_reason_and_a_way_on(
    reason: FailureReason, saved: SavedState, stories: KitStories
) -> None:
    story = failed(reason, saved=saved, stories=stories)
    assert story.reason is not None or saved == "there"
    assert story.first_button in acts(story)
    assert len(acts(story)) == 2
    if saved != "nothing":
        assert "go_back" in acts(story)


def test_a_folder_that_refuses_the_file_leads_to_another_one() -> None:
    story = failed("place_refused", stories=OVER)
    assert story.title == "The kit was not replaced"
    assert story.sentence == "It failed at 'Save'"
    assert story.reason == StoryText("This folder is read-only.", "Save the kit somewhere else.")
    assert story.outcomes == (
        StoryText("Nothing was saved", "The file that was here is unchanged."),
    )
    assert [button.label for button in story.buttons] == ["Choose another folder", "Try again"]


def test_a_file_that_appeared_meanwhile_is_looked_at_again_and_never_just_tried_again() -> None:
    story = failed("not_ready", message="There is now a file with this name.")
    assert story.title == "The kit was not made"
    assert story.reason is not None
    assert story.reason.text == "There is now a file with this name."
    assert acts(story) == ["look_again", "go_back"]


def test_codes_that_can_not_be_read_back_lead_to_the_density_when_it_was_chosen() -> None:
    assert acts(failed("document_unreadable")) == ["try_again", "go_back"]
    chosen = failed("document_unreadable", stories=replace(NEW, own_density=True))
    assert acts(chosen) == ["larger_codes", "try_again"]
