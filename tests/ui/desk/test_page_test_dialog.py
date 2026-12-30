"""Test one scanned page from the result: pick the scan, and read what it is."""

from __future__ import annotations

import shutil
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.pictures.page import Document
from ethernity.app.desk.pictures.wall import Pile
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.printing.page_test import PageTest
from ethernity.app.desk.screens import check_dialog
from ethernity.core.execution_control import cancellation_point
from ethernity.jobs.shared.backup_facts import BackupResult
from tests.support.desk import on_the_desk, some_records
from tests.support.runs import backup_job, held_backup, open_run
from tests.support.samples import SMALLEST_WINDOW
from tests.support.screens import (
    BACKUP,
    OTHER_BACKUP,
    SAVED,
    SHEET,
    closed,
    open_check,
    papers_of,
    scan_of,
)
from tests.support.waiting import wait_for_the_test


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
        await dialog.wait_to_see("This shard is good", "Shard 1 of 3")
        await dialog.press("enter")
        await dialog.wait_to_see("Which scan?")
        await dialog.wait_to_light("sheet.pdf")
        await dialog.press("escape")
        await dialog.wait_until_gone("Which scan?")
        assert dialog.sees("This shard is good")
        await dialog.test_a_page("guide.pdf")
        await dialog.wait_to_see("No codes found")
        assert not dialog.sees("Shard 1 of 3")
        await dialog.press("escape")
        assert await dialog.answer() is False


@on_the_desk
async def test_the_picture_shows_each_page_of_the_scan_with_what_was_found(scans: Path) -> None:
    pages = ((BACKUP, 3), (BACKUP, 10), (SHEET, 1), (OTHER_BACKUP, 1))
    scan_of(scans / "all.pdf", *pages)
    async with open_check(papers=papers_of(1, 2, 3)) as dialog:
        await dialog.test_a_page("all.pdf")
        await dialog.wait_to_see("✓ Page 3 of 10", "✓ Page 10 of 10", "✓ Shard 1 of 3")
        await dialog.wait_to_see("× Another backup")
        # Nobody knows how that one looks, so it isn't drawn like a page of this backup.
        papers = dialog.scan_facts.papers
        assert [shown.paper.fault for shown in papers if shown.page is None] == ["another"]
        assert len(papers) == len(pages)
        # The last page is not full. The picture is told where a full one has its codes.
        # This backup was printed when the first page had fewer codes, so its own count differs.
        (last,) = (shown for shown in papers if shown.full is not None)
        assert last.paper.number == 10 and last.page is not None and last.full is not None
        assert 0 < len(last.page.codes) < len(last.full.codes)


@on_the_desk
async def test_a_scan_without_codes_is_a_plain_paper_that_says_so(scans: Path) -> None:
    scan_of(scans / "guide.pdf", (BACKUP.with_name("recovery_document.pdf"), 1))
    async with open_check(papers=papers_of(1, 2, 3)) as dialog:
        await dialog.test_a_page("guide.pdf")
        # Once in the words and once below the paper.
        await dialog.desk.until(
            lambda: dialog.desk.text.count("× No codes found") == 2, "the words below the paper"
        )


@on_the_desk
async def test_a_design_that_can_not_be_read_changes_nothing_about_the_test(scans: Path) -> None:
    def broken(_document: DocumentPages, /, page: int = 1) -> Document:
        raise ValueError(f"The design has no page {page}")

    scan_of(scans / "page.pdf", (BACKUP, 3))
    async with open_check(papers=papers_of(1, 2, 3, draw=broken)) as dialog:
        await dialog.test_a_page("page.pdf")
        await dialog.wait_to_see("This page is good", "Backup, page 3 of 10", "✓ Page 3 of 10")
        assert "show the error" not in dialog.keys


@on_the_desk
async def test_without_a_picture_of_any_pdf_the_dialog_opens_and_tests(scans: Path) -> None:
    def broken(_document: DocumentPages) -> Pile:
        raise ValueError("The design can't be read")

    scan_of(scans / "page.pdf", (BACKUP, 3))
    async with open_check(papers=replace(papers_of(1, 2, 3), pile_of=broken)) as dialog:
        await dialog.test_a_page("page.pdf")
        await dialog.wait_to_see("This page is good", "✓ Page 3 of 10")
        assert "show the error" not in dialog.keys


@on_the_desk
async def test_a_sheet_is_told_after_a_backup_that_made_none(scans: Path) -> None:
    records = some_records(scans.parent)
    draw = backup_job(held_backup(records, recovery_method="single_phrase")).draw
    assert draw is not None
    scan_of(scans / "sheet.pdf", (SHEET, 1))
    async with open_check(papers=papers_of(draw=draw)) as dialog:
        await dialog.test_a_page("sheet.pdf")
        await dialog.wait_to_see("This shard is good", "✓ Shard 1 of 3")
        assert "show the error" not in dialog.keys


@on_the_desk
async def test_a_long_result_can_be_read_to_its_end(
    scans: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = tuple(
        StoryText(f"Backup, page {number} of 12", "3 of 9 codes were not read. " * 3, "failed")
        for number in range(1, 9)
    )
    answer = PageTest(False, "Not all of this scan is good", "Print these pages again.", lines)
    monkeypatch.setattr(check_dialog, "check_page", lambda _scan, _request: answer)
    scan_of(scans / "scan.pdf", (SHEET, 1))
    async with open_check(size=SMALLEST_WINDOW) as dialog:
        await dialog.test_a_page("scan.pdf")
        await dialog.wait_to_see("Not all of this scan is good", "pgdn read on")
        assert not dialog.sees("page 8 of 12")
        await dialog.press("pagedown", "pagedown")
        await dialog.wait_to_see("page 8 of 12", "pgup read back")
        assert dialog.sees("All the new PDFs")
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
    def real_pdfs(result: BackupResult) -> BackupResult:
        return replace(result, qr_path=BACKUP, shard_paths=SAVED.documents[1:], doc_hash=None)

    scan_of(scans / "page.pdf", (BACKUP, 10))
    async with open_run(held_backup(some_records(tmp_path))) as run:
        run.run.afterwards = real_pdfs
        await run.finish("Your backup is ready")
        await run.press("t")
        await run.wait_to_see("What do you want to test?")
        await run.press("enter")
        await run.wait_for_picker("Which scan?")
        await run.press("slash")
        await run.type("page.pdf")
        await run.press("enter")
        await run.wait_to_see("This page is good", "Backup, page 10 of 10", "All 4 codes read")
        assert run.ticks == []
        await run.press("escape")
        await run.desk.until(lambda: len(run.ticks) == 1, "the tick")
