"""The run of Restore on the desk: from the last look to each way it can end."""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path

import pytest

from ethernity.tasks.models import TaskExecutionResult
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import FILES, open_snapshot
from tests.support.desk_pictures import MANY_FILES
from tests.support.desk_restore import open_restore, with_files

UNSIGNED = open_snapshot(signatures="missing", unsigned=True)


def saved(folder: Path) -> dict[str, int]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.stat().st_size for path in files}


@on_the_desk
async def test_the_files_come_back_into_a_folder_of_their_own(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        assert desk.sees("backup 8d44f129", "3 files, 17.6 KB", "legal/", "accounts.kdbx")
        await desk.press("enter")
        desk.run.go_on_to("written 2")
        await desk.wait_to_see("Restoring your files", "of 3 files", "Prepare files")
        await desk.end("Your files are back", "Open the folder", "A later update may exist")
        assert not desk.sees("not verified")
        assert saved(tmp_path / "restored-files") == dict(FILES)
        # It is over: Home comes next, and nothing of the backup is kept.
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None


@on_the_desk
async def test_a_folder_can_be_opened_during_the_run(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_files(MANY_FILES)) as desk:
        await desk.start()
        desk.run.go_on_to("written 2")
        await desk.wait_to_see("accounts/", "39 files", "open folder")
        inside = min(name for name in MANY_FILES if name.startswith("accounts/"))
        assert not desk.sees(inside.rpartition("/")[2])
        await desk.press("right")
        await desk.wait_to_see(inside.rpartition("/")[2])


@on_the_desk
async def test_clicks_on_the_words_of_the_run_leave_it_alone(tmp_path: Path) -> None:
    stage = "Prepare files"
    async with open_restore(tmp_path, with_files(MANY_FILES)) as desk:
        await desk.start()
        await desk.wait_to_see("Restoring your files", stage)
        place = desk.place_of(stage)
        # Each report writes the line anew, so a click can meet one that was just removed.
        for number in range(1, len(MANY_FILES) + 1):
            await asyncio.to_thread(desk.run.wait_before, f"written {number}")
            desk.click_place(place)
        await desk.end("Your files are back")


@on_the_desk
async def test_the_last_look_of_unsigned_pages_warns_once(tmp_path: Path) -> None:
    async with open_restore(tmp_path, UNSIGNED) as desk:
        await desk.look()
        assert desk.sees("Nobody can tell if these pages")
        assert not desk.sees("Unsigned backups")


@on_the_desk
async def test_files_that_nobody_could_verify_are_not_called_good(tmp_path: Path) -> None:
    async with open_restore(tmp_path, UNSIGNED) as desk:
        desk.run.verified = False
        await desk.start()
        await desk.end("Your files are back, not verified", "Nobody can tell if these pages")


@on_the_desk
async def test_a_warning_of_the_run_is_in_the_result(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        desk.run.warnings = [{"code": "ODD", "message": "One page was read twice", "details": {}}]
        await desk.start()
        await desk.end("Your files are back", "2 things to know", "noted during the run")


@on_the_desk
async def test_a_run_that_was_stopped_saves_nothing_and_can_start_again(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        desk.run.go_on_to("written 1")
        await desk.wait_to_see("of 3 files", "esc stops and saves nothing")
        await desk.press("escape")
        await desk.wait_to_see("Stopping")
        await desk.end("Stopped", "Nothing was saved", "Start again")
        assert not (tmp_path / "restored-files").exists()
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Restore files  r")


@on_the_desk
async def test_without_room_another_folder_can_be_chosen(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        desk.run.error = OSError(errno.ENOSPC, "No space left", str(tmp_path / "restored-files"))
        await desk.end("Your files were not restored", "There is no room for the files.")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Restore the files in")


@on_the_desk
async def test_pages_that_are_gone_lead_back_to_the_backup(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        page = tmp_path / "backup-8d44f129" / "page-1.pdf"
        desk.run.error = FileNotFoundError(errno.ENOENT, "No such file", str(page))
        await desk.end("Your files were not restored", "page-1.pdf is gone.")
        await desk.click("Back to the backup")
        await desk.back()
        await desk.wait_to_see("Restore files  r")


def _lost(result: TaskExecutionResult) -> TaskExecutionResult:
    return result.model_copy(update={"status": "partially_succeeded"})


def _unplugged(_result: TaskExecutionResult) -> TaskExecutionResult:
    raise OSError(errno.ENXIO, "Device not configured")


@pytest.mark.parametrize(
    ("afterwards", "words"),
    [
        (_lost, ("Not all of your files are back", "Some files are missing.")),
        (_unplugged, ("Your files are there, but the save was",)),
    ],
)
@on_the_desk
async def test_what_may_be_there_is_looked_at_and_not_written_twice(
    tmp_path: Path, afterwards, words: tuple[str, ...]
) -> None:
    async with open_restore(tmp_path) as desk:
        desk.run.afterwards = afterwards
        await desk.start()
        await desk.end(*words, "Look in the folder first", "Open the folder")
        assert not desk.sees("Try again")


@on_the_desk
async def test_a_folder_that_is_closed_meanwhile_is_an_ending_and_no_crash(tmp_path: Path) -> None:
    around = tmp_path / "around"
    around.mkdir()
    async with open_restore(tmp_path) as desk:
        await desk.wait_to_see("Restore files  r")
        desk.state.output_path = around / "restored-files"
        await desk.press("m")
        await desk.wait_to_see("More options", "esc close")
        await desk.press("escape")
        await desk.back()
        await desk.look()
        around.chmod(0o000)
        try:
            await desk.press("enter")
            await desk.end("Your files were not restored", "Nothing can be saved in this folder.")
        finally:
            around.chmod(0o700)
