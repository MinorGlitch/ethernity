"""New backup: choosing the files."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from ethernity.app.desk.file_scan import measure_inputs
from ethernity.app.desk.printing.page_plan import BackupCount, backup_count_key, count_backup
from ethernity.jobs.shared.issues import JobIssue
from tests.support.desk import some_records
from tests.support.screens import HeldBackupCount, made_up_backup_count, open_new_backup

# A line break for a file name. Windows refuses the usual one there, but takes this other one (NEL).
LINE_BREAK = "\x85" if sys.platform == "win32" else "\n"


async def test_marking_a_file_and_a_folder_backs_up_exactly_those(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records) as backup:
        await backup.mark("legal", "notes.txt")
        assert backup.state.input_dirs == [records / "legal"]
        assert backup.state.input_paths == [records / "notes.txt"]
        await backup.wait_to_see("2 files, 1.6 KB")

        await backup.mark("legal")
        assert backup.state.marked == (records / "notes.txt",)
        await backup.wait_to_see("1 file, 700 B")


async def test_files_size_and_pages_come_from_the_real_count(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, count=count_backup) as backup:
        await backup.mark("keys.kdbx")
        await backup.wait_to_see("1 file, 800 B", "6 PDFs, about")


async def test_two_quick_presses_mark_and_unmark(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.light("notes.txt")
        await backup.desk.press_at_once("space", "space", "space")
        await backup.wait_to_see("1 file, 700 B")
        await backup.desk.press_at_once("space")
        await backup.wait_until_gone("1 file, 700 B")
        assert backup.state.marked == ()


async def test_a_folder_is_measured_only_when_it_is_marked_or_opened(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path)) as backup:
        await backup.wait_to_see("legal/", "letters/")
        assert "file" not in backup.line_with("legal/")
        await backup.light("legal")
        await backup.press("right")
        await backup.wait_to_see("legal/ 1 file", "will.pdf")
        assert backup.state.marked == ()
        assert "empty" not in backup.line_with("letters/")


@pytest.mark.portability
async def test_names_are_shown_as_text_however_odd_or_long(tmp_path: Path) -> None:
    (tmp_path / "[red]taxes").mkdir()
    (tmp_path / "[red]taxes" / ("long-" * 40 + ".pdf")).write_bytes(b"x")
    (tmp_path / f"line{LINE_BREAK}break.txt").write_bytes(b"x")
    async with open_new_backup(tmp_path) as backup:
        await backup.wait_to_see("[red]taxes/", "line\N{REPLACEMENT CHARACTER}break.txt")
        await backup.press("right")
        await backup.wait_to_see("long-long-", "…")


async def test_a_file_can_be_left_out_of_a_marked_folder(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    (records / "legal" / "deed.pdf").write_bytes(b"d" * 100)
    async with open_new_backup(records, marked=[records / "legal"]) as backup:
        await backup.wait_to_see("legal/ 2 files")
        assert "1.0 KB" in backup.line_with("legal/")
        await backup.light("legal")
        await backup.press("right")
        await backup.wait_to_see("deed.pdf")
        await backup.mark("deed.pdf")
        assert backup.state.marked == (records / "legal" / "will.pdf",)
        await backup.desk.until(lambda: "◐" in backup.line_with("legal/"), "the half mark")


async def test_a_file_that_can_not_be_used_is_not_marked_and_says_why(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    os.symlink(records / "notes.txt", records / "shortcut")
    async with open_new_backup(records) as backup:
        await backup.light("shortcut")
        await backup.press("space")
        await backup.wait_to_see("shortcut can't be backed up: a link")
        assert backup.state.marked == ()


async def test_a_count_finishing_after_the_file_pane_closes_is_ignored(tmp_path: Path) -> None:
    records, count = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=count) as backup:
        await backup.desk.until(lambda: bool(count.states), "the page count")
        screen = backup.host.screen
        worker = next(work for work in screen.workers if work.group == "count")
        # During shutdown the pane can be removed before its screen's workers are cancelled.
        await screen.files.remove()
        before = screen.count
        count.finish_all()
        await worker.wait()
        assert screen.count is before


async def test_a_file_that_is_gone_can_be_left_out(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    gone = records / "old.txt"
    gone.write_bytes(b"o")
    async with open_new_backup(records, marked=[gone, records / "notes.txt"]) as backup:
        await backup.wait_to_see("about")
        gone.unlink()
        # Something else changes, so the files are looked at again.
        await backup.mark("keys.kdbx")
        await backup.wait_to_see("6 PDFs")

    async with open_new_backup(
        records, marked=[gone, records / "notes.txt"], count=count_backup
    ) as (backup):
        await backup.wait_to_see("× 1 file is gone", "Leave it out  x")
        assert "gone" in backup.line_with("old.txt")
        await backup.press("x")
        await backup.wait_until_gone("1 file is gone")
        assert backup.state.marked == (records / "notes.txt",)


def _too_much(state, *, fits: int = 2) -> BackupCount:
    """More than two files are too much, or more than ``fits``."""
    measure = measure_inputs(state.marked)
    if measure.files <= fits:
        return made_up_backup_count(state)
    problem = JobIssue(code="BACKUP_TOO_LARGE", message="1.8 MB too much.", section="files")
    return BackupCount(
        key=backup_count_key(state),
        measure=measure,
        problem=problem,
        packed_bytes=BackupCount.limit_bytes + 1_800_000,
    )


async def test_too_much_for_paper_leads_to_the_biggest_files(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    everything = [records / "legal", records / "keys.kdbx", records / "notes.txt"]
    async with open_new_backup(records, marked=everything, count=_too_much) as backup:
        await backup.wait_to_see("× Too much for paper", "1.8 MB too much", "Show the biggest  b")
        await backup.press("b")
        await backup.wait_to_see("will.pdf  in legal/")
        order = [backup.desk.text.index(name) for name in ("will.pdf", "keys.kdbx", "notes.txt")]
        assert order == sorted(order)
        assert backup.lit is not None and backup.lit.startswith("will.pdf")

        await backup.click("Leave it out")
        await backup.wait_until_gone("Too much for paper")
        assert backup.marked == {"keys.kdbx", "notes.txt"}

        await backup.press("b")
        await backup.wait_to_see("letters/")


@pytest.mark.parametrize("fits", [True, False])
async def test_a_review_after_leaving_out_waits_until_a_count_says_it_fits(
    tmp_path: Path, fits: bool
) -> None:
    records = some_records(tmp_path)
    everything = [records / "legal", records / "keys.kdbx", records / "notes.txt"]
    count = HeldBackupCount(partial(_too_much, fits=2 if fits else 1))
    async with open_new_backup(records, marked=everything, count=count) as backup:
        await backup.desk.until(lambda: len(count.states) == 1, "the first count")
        await backup.wait_to_see("Review pages  r")
        count.finish(0)
        await backup.wait_to_see("× Too much for paper", "Show the biggest  b")
        await backup.press("b")
        await backup.wait_to_see("will.pdf  in legal/", "Leave it out  space")
        await backup.click("Leave it out")
        await backup.desk.until(lambda: len(count.states) == 2, "the second count")

        await backup.wait_to_see("6 PDFs, counting pages")
        assert not backup.sees("Review pages")
        await backup.press("r")
        await backup.desk.settle()
        assert backup.host.reviews == 0

        count.finish(1)
        if fits:
            await backup.desk.until(lambda: backup.host.reviews == 1, "the review")
            await backup.wait_to_see("Review pages  r")
        else:
            await backup.wait_to_see("× Too much for paper", "1.8 MB too much.")
            assert backup.host.reviews == 0


async def test_leave_it_out_never_marks_a_file_again(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    everything = [records / "legal", records / "keys.kdbx", records / "notes.txt"]
    count = partial(_too_much, fits=1)
    async with open_new_backup(records, marked=everything, count=count) as backup:
        await backup.wait_to_see("Show the biggest  b")
        await backup.press("b")
        await backup.wait_to_see("will.pdf  in legal/", "Leave it out  space")

        # One file less is not enough, and the cursor is still on it.
        await backup.click("Leave it out")
        await backup.wait_to_see("× Too much for paper", "Next marked file")
        assert backup.marked == {"keys.kdbx", "notes.txt"}
        assert not backup.sees("Leave it out")

        await backup.click_again("Next marked file")
        await backup.wait_to_light("keys.kdbx")
        await backup.wait_to_see("Leave it out  space")
        assert backup.marked == {"keys.kdbx", "notes.txt"}

        await backup.click_again("Leave it out")
        await backup.wait_until_gone("Too much for paper")
        assert backup.marked == {"notes.txt"}


def _many(state) -> BackupCount:
    """As if the backup were large, so that the panel offers what helps with many files."""
    count = made_up_backup_count(state)
    if count.measure is None:
        return count
    return replace(count, measure=replace(count.measure, files=298, bytes=352_000))


async def test_find_looks_in_the_marked_folders_and_shows_a_file_in_its_folder(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "legal"], count=_many) as backup:
        await backup.wait_to_see("298 files, 352 KB", "find")
        await backup.press("slash")
        await backup.wait_to_see("close find")
        await backup.type("WILL")
        await backup.wait_to_see("1 found", "will.pdf  in legal/")
        assert not backup.sees("keys.kdbx")

        await backup.press("enter", "right")
        await backup.wait_to_light("will.pdf")
        await backup.wait_to_see("keys.kdbx", "legal/ 1 file")
        assert not backup.sees("found")


async def test_escape_closes_find_before_it_goes_home(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "legal"], count=_many) as backup:
        await backup.wait_to_see("298 files")
        await backup.press("slash")
        await backup.wait_to_see("close find")
        await backup.press("escape")
        await backup.wait_until_gone("close find")
        assert not backup.answers
        await backup.press("escape")
        assert await backup.answer() is None


async def test_a_file_from_another_folder_can_be_added(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with open_new_backup(
        records / "legal", marked=[records / "legal" / "will.pdf"]
    ) as backup:
        await backup.press("a")
        await backup.wait_to_see("Add to the backup")
        await backup.press("u")
        await backup.wait_to_see("keys.kdbx")
        await backup.desk.until(lambda: backup.lit == "legal", "the folder it came from")
        await backup.press("down", "down", "space", "enter")
        await backup.wait_until_gone("Add to the backup")
        await backup.desk.until(lambda: len(backup.marked) == 2, "the added file")
        assert backup.marked == {"will.pdf", "keys.kdbx"}
        await backup.wait_to_light("keys.kdbx")


async def test_an_empty_folder_says_so(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    async with open_new_backup(tmp_path, marked=()) as backup:
        await backup.press("right")
        await backup.wait_to_see("empty/", "Mark something to back up")
        await backup.desk.until(
            lambda: backup.line_with("empty/").count("empty") == 2, "the word beside the folder"
        )
