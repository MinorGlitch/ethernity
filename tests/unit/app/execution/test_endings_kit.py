"""What Recovery kit says before, during and after its run."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.outcome import SavedState, ending_from_error, ending_from_result
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.screens.kit_ending import KitStories
from ethernity.jobs.kit.service import KitResult
from ethernity.render.errors import RenderValidationError
from tests.support.runs import button_actions

FILE = Path("/home/ada/paper/recovery_kit_qr.pdf")
NEW = KitStories(folder=FILE, pages=5, replaces=False, own_density=False)
OVER = replace(NEW, replaces=True)
SAVING = RunProgress(can_stop=False)
RESULT = KitResult(output_path=FILE, chunk_count=10, bytes_total=4500, pages=5)


def test_replacing_an_existing_kit_requires_explicit_approval() -> None:
    assert NEW.confirm().first_button == "create"
    review = OVER.confirm()
    assert review.risky and review.first_button == "go_back"
    assert review.place_words == (f"{FILE.parent}{os.sep}", FILE.name)
    assert "old file will be gone" in review.notes[0].text


def test_a_stopped_kit_can_be_started_again() -> None:
    story = OVER.stopped(SAVING)
    assert story.outcomes == (
        StoryText("Nothing was saved", "The file that was here is unchanged."),
    )
    assert button_actions(story) == ["go_back", "start_again"]


def test_a_finished_kit_says_how_to_keep_it() -> None:
    story = NEW.done("done", RESULT, SAVING)
    assert (story.title, story.sentence) == ("Your kit is ready", "1 PDF, 5 pages, checked")
    assert (story.folder, story.place) == (FILE, "file")
    assert button_actions(story) == ["open_pdfs"]
    words = " ".join(f"{step.text} {step.detail}" for step in story.steps)
    assert "100%" in words
    assert "Scan it once and see that it opens" in words
    assert "You still need your backup documents" in words


@pytest.mark.parametrize("saved", ["there", "unknown", "nothing"])
def test_a_kit_missing_after_save_cannot_be_resubmitted(saved: SavedState) -> None:
    ending = ending_from_result(
        replace(RESULT, pages=None), progress=SAVING, saved=saved, stories=NEW
    )
    assert ending.story.reason and not ending.task_is_over
    assert not {"try_again", "start_again", "open_pdfs"} & ending.story.offered
    assert ending.story.folder_to_open == (FILE.parent if saved == "unknown" else None)


def test_an_unconfirmed_replacement_offers_to_inspect_the_parent_folder() -> None:
    ending = ending_from_error(OSError("lost drive"), progress=SAVING, saved="there", stories=OVER)
    assert ending.story.folder_to_open == FILE.parent
    assert button_actions(ending.story) == ["open_folder", "go_back"]
    assert ending.story.reason is None


@pytest.mark.parametrize(("custom", "action"), [(False, "try_again"), (True, "larger_codes")])
def test_unreadable_codes_offer_density_changes_only_for_custom_settings(
    custom: bool, action: str
) -> None:
    ending = ending_from_error(
        RenderValidationError("unreadable"),
        progress=RunProgress(),
        saved="nothing",
        stories=replace(NEW, own_density=custom),
    )
    assert ending.story.first_button == action
    assert "try_again" in ending.story.offered
