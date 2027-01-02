"""The run of Restore on the desk: from the last look to each way it can end."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest
from textual.widgets import Digits

from ethernity.jobs.shared.notices import WorkflowNotice
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.commands import needs_folder_rights
from tests.support.desk import Host
from tests.support.new_place_tasks import RestoreDesk, open_restore
from tests.support.opened_backup import FILES, open_snapshot, with_versions
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW

UNSIGNED = open_snapshot(signatures="missing", unsigned=True)


def saved(folder: Path) -> dict[str, int]:
    files = (path for path in folder.rglob("*") if path.is_file())
    return {path.relative_to(folder).as_posix(): path.stat().st_size for path in files}


async def test_the_files_come_back_into_a_folder_of_their_own(tmp_path: Path) -> None:
    async with open_restore(tmp_path, host=Host()) as desk:
        await desk.look()
        assert desk.sees("backup 8d44f129", "3 files, 17.6 KB", "legal/", "accounts.kdbx")
        assert desk.sees("legal/  1", "Files  2", *NAMES)
        await desk.press("enter")
        await desk.write_all()
        await desk.wait_to_see("Restoring your files", "of 3 files", "Prepare files")
        # No file should have a tick until the folder has been saved.
        assert desk.sees(*NAMES)
        assert ticked(desk) == []
        await desk.end("Your files are back", "Open the folder", "A later update may exist")
        await desk.desk.until(lambda: ticked(desk) == NAMES, "the ticks")
        assert not desk.sees("not verified")
        assert saved(tmp_path / "restored-files") == dict(FILES)
        # It is over: Home comes next, and nothing of the backup is kept.
        await desk.press("escape")
        await desk.wait_to_see("backups that live on paper")
        assert desk.host.opened_backup.source is None
        assert desk.state.inputs.source_paths == []


def ticked(desk: RestoreDesk) -> list[str]:
    """The files that have a tick beside their name."""
    return [name for name in NAMES if desk.sees(f"✓ {name}")]


NAMES = [path.rpartition("/")[2] for path, _ in FILES]
# What the screen says for a warning that has no words of its own.
UNKNOWN_WARNING = "Something was noted during the run."


async def test_after_a_stop_no_file_has_a_tick(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        await desk.press("enter")
        await desk.write_all()
        await desk.wait_to_see("of 3 files", "esc stops and saves nothing")
        await desk.press("escape")
        await desk.wait_to_see("Stopping")
        await desk.end("Stopped", "Nothing was saved", "Start again")
        assert not (tmp_path / "restored-files").exists()
        assert not desk.sees("A later update may exist")
        assert desk.sees(*NAMES)
        assert ticked(desk) == []
        await desk.press("escape")
        await desk.back()
        await desk.wait_to_see("Restore files  r")


async def test_after_a_failure_no_file_has_a_tick_and_the_next_run_begins_anew(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        await desk.write_all()
        desk.run.error = OSError(errno.EIO, "The disk is broken")
        await desk.end("Your files were not restored", "Try again")
        assert ticked(desk) == []
        desk.run.error = None
        desk.run.hold()
        await desk.click("Try again")
        await desk.desk.until(lambda: len(desk.run.restored) == 2, "the second run")
        await desk.desk.until(lambda: desk.papers.state == "running", "the light of the run")
        assert desk.papers.done == 0
        await desk.end("Your files are back")
        await desk.desk.until(lambda: ticked(desk) == NAMES, "the ticks")


@pytest.mark.parametrize("older,size", [(False, SMALLEST_WINDOW), (True, LARGE_WINDOW)])
async def test_only_the_latest_version_warns_about_a_possible_later_update(
    tmp_path: Path, older: bool, size: tuple[int, int]
) -> None:
    snapshot = with_versions(dict(FILES), dict(FILES), foreign_documents=0 if older else 1)
    async with open_restore(tmp_path, snapshot, size=size) as desk:
        await desk.wait_to_see("Restore files  r")
        if older:
            await desk.press("up")
            await desk.desk.until(lambda: desk.chosen_version == "original", "the original")
        await desk.look()
        await desk.press("enter")
        await desk.write_all()
        desk.run.warnings = [
            WorkflowNotice("ODD", "One page was read twice", {}),
            WorkflowNotice("EVEN", "Another page was dark", {}),
        ]
        await desk.end("Your files are back")
        await desk.wait_to_see(UNKNOWN_WARNING)
        assert not desk.sees("Pages of another backup are left out")
        # The line about notes below the files counts those that are there.
        assert desk.sees("1 thing to know, below the files") == (not older)
        assert desk.sees("A later update may exist") == (not older)


async def test_an_ending_that_was_not_verified_after_all_says_so(
    tmp_path: Path,
) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.look()
        await desk.press("enter")
        desk.run.verified = False
        await desk.end("! Your files are back, not verified", "Nobody can tell if these pages")
        assert not desk.sees("✓ Your files")
        assert not desk.sees("A later update may exist") and not desk.sees("to know, below")


async def test_clicks_on_the_words_of_the_run_leave_it_alone(tmp_path: Path) -> None:
    stage = "Prepare files"
    async with open_restore(tmp_path) as desk:
        await desk.start()
        await desk.wait_to_see("Restoring your files", stage)
        place = desk.place_of(stage)
        label, _ = desk.host.get_widget_at(*place)

        async def progress(done: int) -> None:
            desk.run.go_on_to(f"written {done}")
            await desk.desk.until(
                lambda: (
                    desk.papers.done == done
                    and any(
                        digit.is_on_screen and digit.value == str(done)
                        for digit in desk.host.screen.query(Digits)
                    )
                    and desk.sees(stage, "of 3 files")
                ),
                f"{done} of 3 files",
            )

        desk.click_place(place)
        # Hold the mouse down while the first report replaces the line underneath it.
        await desk.desk.pilot.mouse_down(offset=place)
        await progress(1)
        assert not label.is_attached
        assert desk.place_of(stage) == place
        await desk.desk.pilot.mouse_up(offset=place)
        desk.click_place(place)
        await progress(2)
        assert desk.papers.state == "running"
        assert len(desk.run.restored) == 1
        await desk.end("Your files are back")
        assert desk.papers.done == len(FILES)


async def test_files_that_nobody_could_verify_are_not_called_good(tmp_path: Path) -> None:
    async with open_restore(tmp_path, UNSIGNED) as desk:
        await desk.wait_to_see("Nobody can tell if these pages were changed", "Restore files  r")
        await desk.look()
        assert desk.sees("Nobody can tell if these pages")
        assert not desk.sees("Unsigned backups")
        desk.run.verified = False
        await desk.press("enter")
        await desk.end("Your files are back, not verified", "Nobody can tell if these pages")


async def test_without_room_another_folder_can_be_chosen(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        desk.run.error = OSError(errno.ENOSPC, "No space left", str(tmp_path / "restored-files"))
        await desk.end("Your files were not restored", "There is no room for the files.")
        await desk.click("Choose another folder")
        await desk.wait_to_see("Restore the files in")


async def test_pages_that_are_gone_lead_back_to_the_backup(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        await desk.start()
        page = tmp_path / "backup-8d44f129" / "page-1.pdf"
        desk.run.error = FileNotFoundError(errno.ENOENT, "No such file", str(page))
        await desk.end("Your files were not restored", "page-1.pdf is gone.")
        await desk.click("Back to the backup")
        await desk.back()
        await desk.wait_to_see("Restore files  r")


def _unplugged(_result: RestoreResult) -> RestoreResult:
    raise OSError(errno.ENXIO, "Device not configured")


async def test_what_may_be_there_is_looked_at_and_not_written_twice(tmp_path: Path) -> None:
    async with open_restore(tmp_path) as desk:
        desk.run.afterwards = _unplugged
        await desk.start()
        await desk.end(
            "Your files are there, but the save was", "Look in the folder first", "Open the folder"
        )
        # Nobody knows whether they are all there.
        assert ticked(desk) == []
        assert not desk.sees("Try again")


@needs_folder_rights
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
