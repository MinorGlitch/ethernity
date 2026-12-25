"""Replace sheets: what stands in the way, where the sheets are saved, and how the run ends."""

from __future__ import annotations

from pathlib import Path

from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import open_snapshot
from tests.support.desk_replace import FOLDER, open_replace, refused_at_the_end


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
        await desk.wait_to_see("Load signing-key sheets")
        assert not desk.sees("Review pages")


@on_the_desk
async def test_a_folder_that_exists_is_never_used_and_another_name_is(tmp_path: Path) -> None:
    (tmp_path / FOLDER).mkdir()
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Already here", "it won't be replaced", "Change folder  w")
        await desk.press("w")
        await desk.wait_to_see("Save the new sheets as")
        await desk.press("ctrl+u")
        await desk.type("second set")
        await desk.press("enter")
        await desk.wait_to_see("second set/", "new folder here", "Review pages  r")
        await desk.last_look()
        await desk.press("enter")
        await desk.wait_to_see("Your new sheets are ready")
    assert not list((tmp_path / FOLDER).iterdir())
    assert len(list((tmp_path / "second set").iterdir())) == 3


@on_the_desk
async def test_a_folder_that_came_meanwhile_is_seen_when_the_button_is_pressed(
    tmp_path: Path,
) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        (tmp_path / FOLDER).mkdir()
        await desk.press("r")
        await desk.wait_to_see("Already here", "Change folder  w")
        assert desk.task == "replace_recovery_docs"


@on_the_desk
async def test_pages_that_can_not_be_read_in_the_last_look_are_told(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.refuse_unreadable_pages(desk.pages, "Create 3 new sheets?")


@on_the_desk
async def test_a_number_that_was_changed_just_before_is_in_the_last_look(tmp_path: Path) -> None:
    async with open_replace(tmp_path) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.press("down")
        await desk.desk.press_at_once("right", "r")
        await desk.wait_to_see("Create 4 new sheets?", "enter go")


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
        assert desk.sees("Create 4 new sheets?")
    assert not (tmp_path / FOLDER).exists()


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
        assert desk.sees("Create 3 new sheets?", "Enough of the old sheets still open it.")
        await desk.press("enter")
        await desk.wait_to_see("Your new sheets are ready", "enter go")
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None


@on_the_desk
async def test_a_folder_that_was_refused_can_be_changed(tmp_path: Path) -> None:
    async with open_replace(tmp_path, run=refused_at_the_end) as desk:
        await desk.last_look()
        await desk.press("enter")
        await desk.wait_to_see("Your new sheets were not made", "Nothing was saved", "enter go")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Save the new sheets as")
