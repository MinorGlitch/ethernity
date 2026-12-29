"""The run of Rebuild on the desk: from the last look to each way it can end."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from ethernity.tasks.models import TaskExecutionResult
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import BARE, open_rebuild
from tests.support.samples import LARGE_WINDOW


@on_the_desk
async def test_the_new_backup_is_ready_and_the_old_sheets_still_matter(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.start()
        desk.run.go_on_to("begin 1")
        await desk.wait_to_see("Making your new backup")
        await desk.end("Your new backup is ready", "6 PDFs, 15 pages, all checked")
        await desk.wait_to_see("Keep the old shards safe or destroy them")
        await desk.wait_to_see("They hold the same passphrase.", "The passphrase stays the same")
        # It is over: Home comes next, and nothing of the backup is kept.
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None


@on_the_desk
async def test_a_last_look_that_is_refused_says_why_and_makes_nothing(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, size=LARGE_WINDOW) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        desk.refuse("Page 4 of the old backup is missing.")
        await desk.press("r")
        await desk.wait_to_see("Create this new backup?", "Page 4 of the old backup is missing.")
        await desk.press("enter")
        await desk.back()
        await desk.wait_to_see("Review pages  r")
        assert not desk.run.states


@on_the_desk
async def test_the_result_says_which_paper_holds_the_passphrase(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path, BARE) as desk:
        await desk.say_newest()
        await desk.press("g")
        await desk.look("Print the passphrase in the guide?")
        await desk.click("Create 3 PDFs")
        await desk.desk.until(lambda: bool(desk.run.states), "the run")
        await desk.end("Your new backup is ready", "The passphrase is printed in the guide")
        await desk.wait_to_see("The passphrase stays the same")


@on_the_desk
async def test_a_run_that_was_stopped_saves_nothing_and_leads_back(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.start()
        desk.run.go_on_to("begin 1")
        await desk.wait_to_see("Making your new backup", "esc")
        await desk.press("escape")
        await desk.wait_to_see("Stopping")
        await desk.end("Stopped", "Nothing was saved")
        assert not (tmp_path / "backup-new").exists()
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Review pages  r", "You said 02 is the last one.")


@on_the_desk
async def test_without_room_another_folder_can_be_chosen(tmp_path: Path) -> None:
    async with open_rebuild(tmp_path) as desk:
        await desk.say_newest()
        await desk.start()
        desk.run.error = OSError(errno.ENOSPC, "No space left", str(tmp_path / "backup-new"))
        await desk.end("Your new backup was not made", "The disk is full.")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the backup in")


def _lost(result: TaskExecutionResult) -> TaskExecutionResult:
    return result.model_copy(update={"status": "partially_succeeded"})


def _unplugged(_result: TaskExecutionResult) -> TaskExecutionResult:
    raise OSError(errno.ENXIO, "Device not configured")


@pytest.mark.parametrize(
    ("afterwards", "first"),
    [(_lost, "Look for them first"), (_unplugged, "Look in the folder first")],
)
@on_the_desk
async def test_what_may_be_there_is_looked_at_and_not_made_twice(
    tmp_path: Path, afterwards, first: str
) -> None:
    async with open_rebuild(tmp_path) as desk:
        desk.run.afterwards = afterwards
        await desk.say_newest()
        await desk.start()
        await desk.end(first)
        assert not desk.sees("Try again")
