"""New backup: where it is saved, the options, and going on to the review."""

from __future__ import annotations

import copy
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest

from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.issues import TaskIssue
from tests.support.commands import needs_folder_rights
from tests.support.desk import on_the_desk, some_records
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, in_windows
from tests.support.screens import Elsewhere, HeldBackupCount, HeldFolderCheck, open_new_backup
from tests.support.waiting import wait_for_the_test

# A line break for a file name. Windows refuses the usual one there, but takes this other one (NEL).
LINE_BREAK = "\x85" if sys.platform == "win32" else "\n"


@pytest.mark.parametrize("way", ["r", "enter", "click", "enter and r", "twice"])
@on_the_desk
async def test_review_is_asked_for_once(tmp_path: Path, way: str) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "notes.txt"]) as backup:
        await backup.wait_to_see("about 19 pages")
        if way == "click":
            await backup.click("Review pages")
        elif way == "r":
            await backup.press("r")
        elif way == "twice":
            await backup.desk.press_at_once("r", "r")
        else:
            await backup.press("shift+tab")
            await backup.desk.press_at_once(*way.split(" and "))
        await backup.desk.until(lambda: backup.host.reviews > 0, "the review")
        await backup.desk.settle()
        assert backup.host.reviews == 1


@on_the_desk
async def test_review_does_not_wait_for_the_page_count(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.wait_to_see("counting pages")
        await backup.press("r")
        await backup.desk.until(lambda: backup.host.reviews == 1, "the review")
        counting.finish_all()


@on_the_desk
async def test_review_waits_for_a_look_at_the_save_folder(tmp_path: Path) -> None:
    records, looking = some_records(tmp_path), HeldFolderCheck()
    async with open_new_backup(
        records, marked=[records / "notes.txt"], check_folder=looking
    ) as backup:
        await backup.desk.press_at_once("r", "r")
        await backup.desk.settle()
        assert backup.host.reviews == 0
        looking.end.set()
        await backup.desk.until(lambda: backup.host.reviews > 0, "the review")
        await backup.desk.settle()
        assert backup.host.reviews == 1


@on_the_desk
async def test_a_review_waits_for_the_screen_that_requested_it(tmp_path: Path) -> None:
    records, looking = some_records(tmp_path), HeldFolderCheck()
    async with open_new_backup(
        records, marked=[records / "notes.txt"], check_folder=looking
    ) as backup:
        await backup.press("r")
        await backup.go_to(Elsewhere())
        looking.end.set()
        await backup.desk.until(
            lambda: not any(worker.group == "readiness" for worker in backup.host.workers),
            "the folder check to finish while another screen is in front",
        )
        assert backup.host.reviews == 0
        await backup.press("escape")
        await backup.desk.until(lambda: backup.host.reviews == 1, "the original review")


@on_the_desk
async def test_review_waits_for_a_look_at_a_folder_just_chosen(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    looking = HeldFolderCheck(only=records / "legal")
    async with open_new_backup(
        records,
        marked=[records / "notes.txt"],
        save_in=records / "letters",
        check_folder=looking,
    ) as backup:
        await backup.wait_to_see("6 PDFs, about 19 pages")
        await backup.press("w")
        await backup.wait_to_see("Save the backup in")
        await backup.wait_to_light("letters")
        await backup.press("up", "enter")
        await backup.desk.until(lambda: backup.state.output_dir == records / "legal", "the folder")
        await backup.press("r")
        await backup.desk.settle()
        assert backup.host.reviews == 0
        looking.end.set()
        await backup.desk.until(lambda: backup.host.reviews == 1, "the review")


@on_the_desk
async def test_review_right_after_a_mark_includes_it(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        await backup.desk.press_at_once("space", "r")
        await backup.desk.until(lambda: backup.host.reviews == 1, "the review")
        assert backup.marked == {"notes.txt"}


@on_the_desk
async def test_review_with_nothing_marked_says_so_and_goes_to_the_files(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        await backup.press("shift+tab", "enter")
        await backup.desk.until(
            lambda: backup.desk.text.count("Mark something to back up") == 2, "the reason"
        )
        assert backup.host.reviews == 0
        await backup.press("space")
        await backup.desk.until(lambda: backup.marked == {"notes.txt"}, "the mark")


@needs_folder_rights
@on_the_desk
async def test_a_read_only_folder_says_so_and_another_can_be_chosen(tmp_path: Path) -> None:
    records, locked = some_records(tmp_path), tmp_path / "locked"
    locked.mkdir(mode=0o500)
    async with open_new_backup(records, marked=[records / "notes.txt"], save_in=locked) as backup:
        await backup.wait_to_see(
            "× Can't save here", "this folder is read-only", "Change folder  w"
        )
        await backup.press("r")
        await backup.desk.settle()
        assert backup.host.reviews == 0

        await backup.click("Change folder")
        await backup.wait_to_see("Save the backup in")
        await backup.wait_to_light("locked")
        await backup.press("down", "enter")
        await backup.wait_to_see("6 PDFs, about 19 pages")
        assert backup.state.output_dir == records


@on_the_desk
async def test_a_file_as_save_folder_is_refused(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(
        records, marked=[records / "legal"], save_in=records / "notes.txt"
    ) as backup:
        await backup.wait_to_see("× Can't save here", "Change folder  w")


@on_the_desk
async def test_the_save_place_is_shown_as_text_that_fits(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    place = tmp_path / ("\N{CJK UNIFIED IDEOGRAPH-6587}" * 40) / f"[red]new{LINE_BREAK}place"
    place.mkdir(parents=True)
    async with open_new_backup(records, save_in=place) as backup:
        await backup.wait_to_see(
            "backup-‹id›/", "[red]new\N{REPLACEMENT CHARACTER}place/", "Review pages  r"
        )
        await backup.press("w")
        await backup.wait_to_see("Save the backup in")
        await backup.press("escape")
        await backup.wait_until_gone("Save the backup in")
        assert backup.state.output_dir == place


@on_the_desk
async def test_saving_where_one_looks_says_here(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.wait_to_see("backup-‹id›/", "new folder here")


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW, LARGE_WINDOW)
@on_the_desk
async def test_a_changed_option_is_named_beside_the_button_with_its_whole_value(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    async with open_new_backup(some_records(tmp_path), size=size) as backup:
        await backup.press("m")
        await backup.wait_to_see("More options", "QR code density")
        await backup.press("down", "left")
        await backup.desk.until(lambda: backup.state.qr_chunk_size is not None, "the density")
        await backup.press("escape")
        await backup.wait_until_gone("More options")
        await backup.wait_to_see("QR code", f": {backup.state.qr_chunk_size} bytes")


@on_the_desk
async def test_two_changed_options_are_counted_beside_the_button(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, keep_paths_from=records) as backup:
        await backup.wait_to_see("Keep paths from: ")
        await backup.press("m")
        await backup.wait_to_see("More options", "QR code density")
        await backup.press("down", "left", "escape")
        await backup.wait_until_gone("More options")
        await backup.wait_to_see("2 options changed")


@in_windows(SMALLEST_WINDOW, USUAL_WINDOW, LARGE_WINDOW)
@on_the_desk
async def test_a_long_option_leaves_room_for_the_save_folder_and_the_button(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    records, saved = some_records(tmp_path), tmp_path / "usb-stick"
    long = records / "long-archive-name-for-responsive-layout-testing"
    long.mkdir()
    (long / "a.txt").write_bytes(b"a")
    async with open_new_backup(
        records, marked=[long], keep_paths_from=long, save_in=saved, size=size
    ) as backup:
        await backup.wait_to_see("about 19 pages", "Keep", ": long", "Review pages  r")
        assert "usb-stick/" in backup.line_with("PDFs, about")


@on_the_desk
async def test_the_folder_to_keep_paths_from_can_be_chosen_and_dropped(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "legal"]) as backup:
        await backup.press("m")
        await backup.wait_to_see("More options")
        await backup.press("enter")
        await backup.wait_to_see("Keep paths from", "This folder")
        await backup.press("full_stop")
        await backup.desk.until(lambda: backup.state.base_dir == records, "the folder")
        await backup.press("enter")
        await backup.wait_to_see("This folder")
        await backup.press("escape")
        await backup.wait_until_gone("This folder")
        assert backup.state.base_dir == records
        await backup.press("enter")
        await backup.wait_to_see("This folder")
        await backup.press("x")
        await backup.desk.until(lambda: backup.state.base_dir is None, "automatic")


@on_the_desk
async def test_changed_settings_are_followed(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.wait_to_see("any 2 of 3 shards")
        await backup.press("m")
        await backup.wait_to_see("More options")
        settings = copy.deepcopy(backup.host.tasks.settings)
        settings.set_setting_value("backup_shard_count", 5)
        settings.set_setting_value("backup_shard_threshold", 3)
        backup.host.apply_defaults(settings)
        await backup.press("escape")
        await backup.wait_to_see("any 3 of 5 shards")
        # What is chosen now goes to the task the app has now.
        await backup.press("tab", "right")
        await backup.desk.until(lambda: backup.state.shard_count == 6, "the sixth shard")


@on_the_desk
async def test_escape_goes_home_and_keeps_what_was_entered(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.mark("notes.txt")
        await backup.press("escape")
        assert await backup.answer() is None
        assert backup.marked == {"notes.txt"}


@contextmanager
def held_marks() -> Iterator[tuple[Event, Event]]:
    """Hold each mark while it is stored, as a slow drive does, until the second event is set.

    The first event says that one is being stored.
    """
    storing, go_on = Event(), Event()
    store = BackupRequest.mark

    def slow(state: BackupRequest, path: Path) -> TaskIssue | None:
        storing.set()
        wait_for_the_test(go_on, "the mark")
        return store(state, path)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(BackupRequest, "mark", slow)
        try:
            yield storing, go_on
        finally:
            go_on.set()


@on_the_desk
async def test_two_toggles_on_a_slow_drive_run_once_each_before_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = some_records(tmp_path)
    writes: list[Path] = []
    mark = BackupRequest.mark

    def record(state: BackupRequest, path: Path) -> TaskIssue | None:
        writes.append(path)
        return mark(state, path)

    async with open_new_backup(records, marked=[records / "keys.kdbx"]) as backup:
        await backup.light("notes.txt")
        monkeypatch.setattr(BackupRequest, "mark", record)
        with held_marks() as (storing, go_on):
            await backup.press("space")
            await backup.desk.until(storing.is_set, "the first mark")
            await backup.desk.press_at_once("space", "r")
            await backup.desk.settle()
            assert backup.host.reviews == 0
            go_on.set()
            await backup.desk.until(lambda: backup.host.reviews == 1, "review after both edits")
        assert writes == [records / "notes.txt"]
        assert backup.marked == {"keys.kdbx"}


@on_the_desk
async def test_escape_waits_for_a_mark_that_is_still_being_stored(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        with held_marks() as (storing, go_on):
            await backup.press("space")
            await backup.desk.until(storing.is_set, "the mark to be stored")
            await backup.press("escape")
            await backup.desk.settle()
            assert not backup.answers
            assert backup.desk.open_task == "backup"
            go_on.set()
            assert await backup.answer() is None
        assert backup.marked == {"notes.txt"}


@on_the_desk
async def test_escape_in_the_same_instant_as_a_mark_keeps_it(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        await backup.desk.press_at_once("space", "escape")
        assert await backup.answer() is None
        assert backup.marked == {"notes.txt"}


@on_the_desk
async def test_quitting_asks_about_a_mark_that_is_still_being_stored(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        with held_marks() as (storing, go_on):
            await backup.press("space")
            await backup.desk.until(storing.is_set, "the mark to be stored")
            await backup.press("ctrl+q")
            await backup.wait_to_see("Quit and lose this?", "Just now", "a change of the files")
            await backup.press("enter")
            await backup.wait_until_gone("Quit and lose this?")
            go_on.set()
            await backup.desk.until(lambda: backup.marked == {"notes.txt"}, "the mark")
        assert not backup.desk.closed


@on_the_desk
async def test_the_keys_do_nothing_while_the_app_is_leaving(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "notes.txt"]) as backup:
        await backup.wait_to_see("about 19 pages")
        backup.host.screen.disabled = True
        await backup.press("r", "m")
        await backup.desk.settle()
        assert backup.host.reviews == 0
        assert not backup.sees("More options")


@on_the_desk
async def test_help_is_asked_of_the_app(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.press("question_mark")
        await backup.desk.until(lambda: backup.host.asked_for_help == 1, "the help")
