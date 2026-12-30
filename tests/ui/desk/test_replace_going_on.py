"""Replace sheets: what stands in the way, where the sheets are saved, and how the run ends."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.panels.replace import SheetValues
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import ReplacementResult
from tests.support.commands import needs_folder_rights
from tests.support.desk import on_the_desk
from tests.support.opened_backup import HeldChecks, open_snapshot
from tests.support.samples import SMALLEST_WINDOW, USUAL_WINDOW, in_windows
from tests.support.update_tasks import (
    NEW_SHARDS_FOLDER,
    open_replace,
    shards_refused_at_the_end,
    shards_saved_at_once,
)


@on_the_desk
async def test_a_queued_shard_review_cannot_open_over_restore(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        choices = desk.screen.query_one(SheetValues)
        await desk.go_to("1", "restore")
        choices.post_message(SheetValues.ReviewAsked())
        await desk.desk.settle()
        assert desk.task == "restore"


@on_the_desk
async def test_first_it_has_to_be_known_whether_there_is_a_newer_update(tmp_path: Path) -> None:
    async with open_replace(tmp_path, answered=False) as desk:
        await desk.wait_to_see("Did you ever print", "1 question left", "Review pages")
        await desk.press("r")
        assert desk.task == "replace_recovery_docs"
        await desk.press("n")
        await desk.wait_to_see("You said", "3 PDFs, 3 pages", "Review pages  r")


@on_the_desk
async def test_a_sealed_backup_says_what_it_needs_and_can_not_go_on(tmp_path: Path) -> None:
    async with open_replace(tmp_path, open_snapshot(sealed=True), answered=False) as desk:
        await desk.wait_to_see("Load signing-key shards")
        assert not desk.sees("Review pages")


@on_the_desk
async def test_a_folder_that_exists_is_never_used_and_another_name_is(tmp_path: Path) -> None:
    (tmp_path / NEW_SHARDS_FOLDER).mkdir()
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Already here", "it won't be replaced", "Change folder  w")
        await desk.press("w")
        await desk.wait_to_see("Save the new shards as")
        await desk.press("ctrl+u")
        await desk.type("second set")
        await desk.press("enter")
        await desk.wait_to_see("second set/", "new folder here", "Review pages  r")
        await desk.last_look()
        await desk.press("enter")
        await desk.wait_to_see("Your new shards are ready")
    assert not list((tmp_path / NEW_SHARDS_FOLDER).iterdir())
    assert len(list((tmp_path / "second set").iterdir())) == 3


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW)
@pytest.mark.parametrize(
    ("closed", "reason"),
    [
        pytest.param(False, "it won't be replaced", id="exists"),
        pytest.param(
            True, "this folder can't be made here", id="closed", marks=needs_folder_rights
        ),
    ],
)
@on_the_desk
async def test_why_a_folder_is_refused_is_told_whole_beside_changed_options(
    tmp_path: Path, size: tuple[int, int], closed: bool, reason: str
) -> None:
    if closed:
        tmp_path.chmod(0o500)
    else:
        (tmp_path / NEW_SHARDS_FOLDER).mkdir()
    try:
        async with open_replace(tmp_path, size=size) as desk:
            await desk.press("down", "down", "down", "right")
            await desk.wait_to_see("own shards")
            await desk.options()
            # One key changes both numbers for the sheets of the signing key.
            await desk.press("down", "down", "right", "escape")
            await desk.back()
            await desk.wait_to_see(NEW_SHARDS_FOLDER, reason, "Change folder  w")
            # They are counted again once the folder is fine.
            tmp_path.chmod(0o700)
            await desk.press("w")
            await desk.wait_to_see("Save the new shards as")
            await desk.press("ctrl+u")
            await desk.type("other")
            await desk.press("enter")
            await desk.wait_to_see("other/", "new folder here", "2 options changed")
    finally:
        tmp_path.chmod(0o700)


@on_the_desk
async def test_a_folder_that_came_meanwhile_is_seen_when_the_button_is_pressed(
    tmp_path: Path,
) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        (tmp_path / NEW_SHARDS_FOLDER).mkdir()
        await desk.press("r")
        await desk.wait_to_see("Already here", "Change folder  w")
        assert desk.task == "replace_recovery_docs"


@on_the_desk
async def test_pages_that_can_not_be_read_in_the_last_look_are_told(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.refuse_unreadable_pages(desk.pages, "Create 3 new shards?")


@on_the_desk
async def test_a_number_that_was_changed_just_before_is_in_the_last_look(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.press("down")
        await desk.desk.press_at_once("right", "r")
        await desk.wait_to_see("Create 4 new shards?", "enter go")


@on_the_desk
async def test_a_paper_that_is_changed_after_r_is_in_the_last_look(tmp_path: Path) -> None:
    look, made = HeldChecks(), []

    def run(state: ReplacementRecoveryRequest) -> ReplacementResult:
        made.append(state.paper_size)
        return shards_saved_at_once(state)

    async with open_replace(tmp_path, check_folder=look, run=run) as desk:
        try:
            await desk.wait_to_see("Review pages  r")
            await desk.nothing_at_work()
            await desk.click("■")
            await desk.wait_to_see("s paper size")
            look.hold()
            await desk.press("r")
            await look.begin()
            await desk.press("s")
            await desk.desk.until(lambda: desk.state.paper_size == "LETTER", "the other paper")
        finally:
            look.end.set()
        # The r still counts, for the paper that was chosen after it.
        await desk.wait_to_see("Create 3 new shards?", "enter go")
        await desk.press("enter")
        await desk.wait_to_see("Your new shards are ready")
        assert made == ["LETTER"]


@on_the_desk
async def test_r_behind_a_dialog_opens_the_last_look_after_it(tmp_path: Path) -> None:
    look = HeldChecks()
    async with open_replace(tmp_path, check_folder=look) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.nothing_at_work()
        await desk.look_behind_the_help(look)
        await desk.wait_to_see("Create 3 new shards?", "enter go")


@on_the_desk
async def test_going_back_from_the_last_look_keeps_everything(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.press("down", "right")
        await desk.wait_to_see("4 PDFs, 4 pages")
        await desk.last_look()
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("plus any 2 of 4", "4 PDFs, 4 pages")
        await desk.last_look()
        assert desk.sees("Create 4 new shards?")
    assert not (tmp_path / NEW_SHARDS_FOLDER).exists()


@on_the_desk
async def test_the_last_look_has_no_warnings_when_nothing_is_wrong(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.last_look()
        assert not desk.sees("may not contain the latest")
        assert not desk.sees("No separate signing-key")


@on_the_desk
async def test_after_the_sheets_are_made_comes_home(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.last_look()
        assert desk.sees("Create 3 new shards?", "Enough of the old shards still open it.")
        await desk.press("enter")
        await desk.wait_to_see("Your new shards are ready", "enter go")
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None


@on_the_desk
async def test_a_folder_that_was_refused_can_be_changed(tmp_path: Path) -> None:
    async with open_replace(tmp_path, run=shards_refused_at_the_end) as desk:
        await desk.last_look()
        await desk.press("enter")
        await desk.wait_to_see("Your new shards were not made", "Nothing was saved", "enter go")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the new shards as")
