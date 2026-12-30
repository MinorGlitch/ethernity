"""New backup: the page counts, which take a while."""

from __future__ import annotations

from pathlib import Path

from ethernity.app.desk.printing.page_plan import BackupCount, backup_count_key
from ethernity.jobs.shared.issues import TaskIssue
from tests.support.desk import on_the_desk, some_records
from tests.support.screens import HeldBackupCount, made_up_backup_count, open_new_backup


@on_the_desk
async def test_no_page_count_is_shown_until_it_is_known(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.wait_to_see("6 PDFs, counting pages", "1 file, 700 B")
        assert "…" in backup.line_with("Recovery guide")
        assert not backup.sees("about")
        counting.finish(0)
        await backup.wait_to_see("6 PDFs, about 106 pages", "/ about 101")


@on_the_desk
async def test_measuring_then_counting_does_one_destination_check(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    checks: list[Path] = []

    async with open_new_backup(
        records,
        marked=[records / "notes.txt"],
        save_in=records / "legal",
        check_folder=checks.append,
        count=counting,
    ) as backup:
        await backup.wait_to_see("counting pages", "1 file, 700 B")
        counting.finish_all()
        await backup.wait_to_see("about 106 pages")
        assert checks == [records / "legal"]


@on_the_desk
async def test_page_counts_go_at_once_when_the_files_change(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.desk.until(lambda: len(counting.states) == 1, "the first count")
        counting.finish(0)
        await backup.wait_to_see("about 106 pages")
        await backup.mark("keys.kdbx")
        assert not backup.sees("about 106")
        assert not backup.sees("about 101")
        counting.finish_all()


@on_the_desk
async def test_a_late_answer_for_old_files_is_ignored(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.desk.until(lambda: len(counting.states) == 1, "the first count")
        await backup.mark("keys.kdbx")
        await backup.desk.until(lambda: len(counting.states) == 2, "the second count")
        await backup.wait_for_counts_at_work(2)
        counting.finish(0)
        await backup.wait_for_counts_at_work(1)
        await backup.desk.settle()
        assert backup.sees("counting pages")
        assert not backup.sees("101")
        assert not backup.sees("106")
        counting.finish(1)
        await backup.wait_to_see("about 107 pages")


@on_the_desk
async def test_a_count_works_on_a_copy_of_the_backup(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.desk.until(lambda: len(counting.states) == 1, "the count")
        assert counting.states[0] is not backup.state
        assert counting.states[0].input_paths is not backup.state.input_paths
        counting.finish_all()


@on_the_desk
async def test_coming_back_does_not_count_the_same_files_again(tmp_path: Path) -> None:
    records, counting = some_records(tmp_path), HeldBackupCount()
    async with open_new_backup(records, marked=[records / "notes.txt"], count=counting) as backup:
        await backup.desk.until(lambda: len(counting.states) == 1, "the count")
        counting.finish(0)
        await backup.wait_to_see("about 106 pages")
        await backup.press("m")
        await backup.wait_to_see("More options")
        await backup.press("escape")
        await backup.wait_until_gone("More options")
        await backup.wait_to_see("about 106 pages")
        assert len(counting.states) == 1


@on_the_desk
async def test_a_failed_count_says_why(tmp_path: Path) -> None:
    def fail(state) -> BackupCount:
        problem = TaskIssue(
            code="BACKUP_PAGES_NOT_COUNTED",
            message="The pages of this backup can't be counted",
            section="print",
        )
        return BackupCount(key=backup_count_key(state), problem=problem)

    records = some_records(tmp_path)
    async with open_new_backup(records, marked=[records / "notes.txt"], count=fail) as backup:
        await backup.wait_to_see("× Pages can't be counted", "The pages of this backup can't be")
        assert "…" not in backup.line_with("Recovery guide")


@on_the_desk
async def test_nothing_marked_asks_for_something(tmp_path: Path) -> None:
    async with open_new_backup(some_records(tmp_path), count=made_up_backup_count) as backup:
        await backup.wait_to_see("Mark something to back up", "Recovery guide")
        assert "●" in backup.line_with("Mark something to back up")
        assert not backup.sees("counting")
