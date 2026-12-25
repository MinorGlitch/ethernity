"""Test one scanned page from the result: pick the scan, and read what it is."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest

from ethernity.app.desk import check_dialog
from ethernity.core.execution_control import cancellation_point
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.page_test import PageTest
from ethernity.tasks.recovery_check import GeneratedRecoveryCheckRequest
from tests.support.desk import wait_for_the_test
from tests.support.desk_backup import on_the_desk
from tests.support.desk_check import BACKUP, SAVED, SHEET, closed, open_check, scan_of
from tests.support.desk_dialogs import some_records
from tests.support.desk_run import held_backup, open_run


@pytest.fixture(autouse=True)
def scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder that the picker shows first."""
    folder = tmp_path / "scans"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@on_the_desk
async def test_a_good_page_says_which_one_it_is_and_the_dialog_answers_yes(scans: Path) -> None:
    scan_of(scans / "p [red].pdf", (BACKUP, 3))
    async with open_check() as dialog:
        await dialog.test_a_page("p [red].pdf")
        await dialog.wait_to_see(
            "This page is good", "It belongs to this backup", "Backup, page 3 of 10", "All 9 codes"
        )
        await dialog.press("escape")
        assert await dialog.answer() is True


@on_the_desk
async def test_another_page_can_follow_and_the_last_one_counts(scans: Path) -> None:
    scan_of(scans / "sheet.pdf", (SHEET, 1))
    scan_of(scans / "guide.pdf", (BACKUP.with_name("recovery_document.pdf"), 1))
    async with open_check() as dialog:
        await dialog.test_a_page("sheet.pdf")
        await dialog.wait_to_see("This sheet is good", "Recovery sheet 1 of 3")
        await dialog.press("enter")
        await dialog.wait_to_see("Which scan?")
        await dialog.wait_to_light("sheet.pdf")
        await dialog.press("escape")
        await dialog.wait_until_gone("Which scan?")
        assert dialog.sees("This sheet is good")
        await dialog.test_a_page("guide.pdf")
        await dialog.wait_to_see("No codes found")
        assert not dialog.sees("Recovery sheet 1 of 3")
        await dialog.press("escape")
        assert await dialog.answer() is False


@on_the_desk
async def test_one_page_test_runs_at_a_time_and_can_be_stopped(
    scans: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, go_on = threading.Event(), threading.Event()
    tested: list[str] = []

    def held(scan: Path, _request: GeneratedRecoveryCheckRequest) -> PageTest:
        tested.append(scan.name)
        started.set()
        wait_for_the_test(go_on, "the test of the page")
        cancellation_point()
        raise AssertionError("The test went on")

    monkeypatch.setattr(check_dialog, "check_page", held)
    scan_of(scans / "scan.pdf", (SHEET, 1))
    async with open_check() as dialog:
        await dialog.test_a_page("scan.pdf")
        await dialog.wait_to_see("Testing the page", "scan.pdf")
        await dialog.desk.until(started.is_set, "the test")
        assert dialog.keys == "esc stop"
        await dialog.press("enter", "enter", "escape")
        await dialog.wait_to_see("Stopping")
        go_on.set()
        assert await dialog.answer() is False
        assert tested == ["scan.pdf"]


@on_the_desk
async def test_an_error_nobody_expects_fails_the_page_and_not_the_app(scans: Path) -> None:
    def broken() -> GeneratedRecoveryCheckRequest:
        raise OSError("The settings can't be read")

    scan_of(scans / "scan.pdf", (SHEET, 1))
    async with open_check(broken) as dialog:
        await dialog.test_a_page("scan.pdf")
        await dialog.wait_to_see("The page can't be tested", "show the error")
        await dialog.press("e")
        await dialog.wait_to_see("The settings can't be read")


@on_the_desk
async def test_a_page_is_not_compared_when_the_access_to_the_new_pdfs_is_lost(
    tmp_path: Path, scans: Path
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    request = GeneratedRecoveryCheckRequest((shutil.copy(BACKUP, drive / "backup.pdf"),))
    scan_of(scans / "scan.pdf", (BACKUP, 1))
    async with open_check(lambda: request) as dialog:
        with closed(drive):
            await dialog.test_a_page("scan.pdf")
            await dialog.wait_to_see("The page can't be compared", "Is the drive still connected?")


@on_the_desk
async def test_from_the_result_a_scanned_page_of_the_new_backup_is_tested(
    tmp_path: Path, scans: Path
) -> None:
    def real_pdfs(result: TaskExecutionResult) -> TaskExecutionResult:
        return result.model_copy(update={"recovery_check_paths": SAVED.documents, "details": ()})

    scan_of(scans / "page.pdf", (BACKUP, 10))
    async with open_run(held_backup(some_records(tmp_path))) as run:
        run.run.afterwards = real_pdfs
        await run.finish("Your backup is ready")
        await run.press("t")
        await run.wait_to_see("What do you want to test?")
        await run.press("enter")
        await run.wait_to_see("Which scan?", "Type a path")
        await run.press("slash")
        await run.type("page.pdf")
        await run.press("enter")
        await run.wait_to_see("This page is good", "Backup, page 10 of 10", "All 4 codes read")
        assert run.ticks == []
        await run.press("escape")
        await run.desk.until(lambda: len(run.ticks) == 1, "the tick")
