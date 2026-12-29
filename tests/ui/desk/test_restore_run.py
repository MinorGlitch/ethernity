"""The run of Restore on the desk: from the last look to each way it can end."""

from __future__ import annotations

import asyncio
import errno
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

import pytest

from ethernity.app.desk.files_picture import FilesPicture
from ethernity.tasks.endings.restore import RestoreStories
from ethernity.tasks.models import TaskExecutionResult
from tests.support.commands import needs_folder_rights
from tests.support.desk import on_the_desk
from tests.support.new_place_tasks import RestoreDesk, open_restore
from tests.support.opened_backup import FILES, open_snapshot, with_files
from tests.support.samples import LARGE_WINDOW, MANY_FILES, SMALLEST_WINDOW, in_windows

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


def ticked(desk: RestoreDesk) -> list[str]:
    """The files that have a tick beside their name."""
    names = [path.rpartition("/")[2] for path, _ in FILES]
    return [name for name in names if desk.sees(f"✓ {name}")]


NAMES = [path.rpartition("/")[2] for path, _ in FILES]
# What the screen says for a warning that has no words of its own.
UNKNOWN_WARNING = "Something was noted during the run."


@on_the_desk
async def test_every_file_has_a_paper_from_the_last_look_to_the_end(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        assert desk.sees("legal/  1", "Files  2", *NAMES)
        await desk.press("enter")
        await desk.write_all()
        # All are written, but not one is in its folder yet.
        assert desk.sees(*NAMES)
        assert ticked(desk) == []
        await desk.end("Your files are back")
        await desk.desk.until(lambda: ticked(desk) == NAMES, "the ticks")


@on_the_desk
async def test_the_picture_is_never_ahead_of_the_run(tmp_path: Path) -> None:
    async with open_restore(tmp_path, with_files(MANY_FILES)) as desk:
        await desk.start()
        for number in range(1, len(MANY_FILES), 60):
            await asyncio.to_thread(desk.run.wait_before, f"written {number}")
            assert desk.papers.done < number
        await desk.end("Your files are back")
        assert desk.papers.done == len(MANY_FILES)


@on_the_desk
async def test_after_a_stop_no_file_has_a_tick_and_all_are_grey(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        await desk.write_all()
        await desk.press("escape")
        await desk.wait_to_see("Stopping")
        assert desk.papers.state == "given up"
        await desk.end("Stopped", "Nothing was saved")
        assert desk.papers.state == "given up"
        assert desk.sees(*NAMES)
        assert ticked(desk) == []


@on_the_desk
async def test_after_a_failure_no_file_has_a_tick_and_the_next_run_begins_anew(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        await desk.write_all()
        desk.run.error = OSError(errno.EIO, "The disk is broken")
        await desk.end("Your files were not restored", "Try again")
        assert desk.papers.state == "given up"
        assert ticked(desk) == []
        desk.run.error = None
        desk.run.hold()
        await desk.click("Try again")
        await desk.desk.until(lambda: len(desk.run.restored) == 2, "the second run")
        await desk.desk.until(lambda: desk.papers.state == "running", "the light of the run")
        assert desk.papers.done == 0
        await desk.end("Your files are back")
        await desk.desk.until(lambda: ticked(desk) == NAMES, "the ticks")


@on_the_desk
async def test_the_files_do_not_move_when_the_notes_come(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        before = desk.host.screen.query_one(FilesPicture).region
        await desk.press("enter")
        await desk.end("Your files are back", "A later update may exist")
        assert desk.host.screen.query_one(FilesPicture).region == before


@in_windows(SMALLEST_WINDOW, LARGE_WINDOW)
@pytest.mark.parametrize("found", ["a later update", "a page of another backup", "nothing to know"])
@on_the_desk
async def test_the_files_do_not_move_when_the_run_knows_more(
    tmp_path: Path, found: str, size: tuple[int, int]
) -> None:
    """The last look has a line for what it knows. An ending can know more, less or something else.

    What has no place below the files is in the panel beside them, and nothing is left out.
    """

    foreign = 1 if found == "a page of another backup" else 0
    snapshot = with_files(dict(FILES), foreign_documents=foreign)
    known = mock.patch.object(RestoreStories, "_cautions", lambda self, *, verified: ())
    with known if found == "nothing to know" else nullcontext():
        async with open_restore(tmp_path, snapshot, size=size) as desk:
            await desk.look()
            picture = desk.host.screen.query_one(FilesPicture)
            before = picture.region
            await desk.press("enter")
            await desk.write_all()
            assert picture.region == before
            desk.run.warnings = [
                {"code": "ODD", "message": "One page was read twice", "details": {}},
                {"code": "EVEN", "message": "Another page was dark", "details": {}},
            ]
            await desk.end("Your files are back")
            await desk.wait_to_see(UNKNOWN_WARNING)
            assert picture.region == before
            assert not desk.sees("Pages of another backup are left out")
            # The line about notes below the files counts those that are there.
            assert desk.sees("1 thing to know, below the files") == (found != "nothing to know")
            assert desk.sees("A later update may exist") == (found != "nothing to know")


@on_the_desk
async def test_an_ending_that_was_not_verified_after_all_says_so_and_moves_nothing(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        picture = desk.host.screen.query_one(FilesPicture)
        before = picture.region
        await desk.press("enter")
        desk.run.verified = False
        await desk.end("Your files are back, not verified", "Nobody can tell if these pages")
        assert picture.region == before
        assert not desk.sees("A later update may exist") and not desk.sees("to know, below")


@on_the_desk
async def test_the_files_do_not_move_when_the_run_is_stopped(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        before = desk.host.screen.query_one(FilesPicture).region
        await desk.press("enter")
        await desk.write_all()
        await desk.press("escape")
        await desk.end("Stopped", "Nothing was saved")
        # There is nothing to know about files that are not there.
        assert not desk.sees("A later update may exist")
        assert desk.host.screen.query_one(FilesPicture).region == before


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
        # The line counts the note below the files, and the one of the run is under it.
        await desk.end("Your files are back", "1 thing to know, below", UNKNOWN_WARNING)
        assert desk.sees("A later update may exist")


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
        # Nobody knows whether they are all there.
        assert ticked(desk) == []
        assert not desk.sees("Try again")


@needs_folder_rights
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
