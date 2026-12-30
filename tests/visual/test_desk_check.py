"""Pictures of the dialog that tests a printed page, or all the new PDFs."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, chdir
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import pytest

from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryPassphraseRequired
from ethernity.app.desk.printing.page_test import PageTest, TestedPaper as Paper
from ethernity.app.desk.screens import check_dialog
from tests.support.pictures import Picture, check_picture, photograph
from tests.support.samples import DOUBLE_WINDOW, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.screens import (
    BACKUP,
    OTHER_BACKUP,
    SHEET,
    Check,
    OpenCheck,
    open_check,
    papers_of,
    saved_pdfs,
    scan_of,
)
from tests.support.waiting import wait_for_the_test

_SCAN = "scan-of-monday.pdf"
_GUIDE = BACKUP.with_name("recovery_document.pdf")


@asynccontextmanager
async def _page_tested(
    size: Size, *pages: tuple[Path, int], backup_pages: int = 10
) -> AsyncIterator[OpenCheck]:
    """The dialog after a scan of these pages was picked."""

    papers = papers_of(1, 2)
    papers = replace(papers, backup=replace(papers.backup, pages=backup_pages))
    with TemporaryDirectory() as folder, chdir(folder):
        scan_of(Path(folder) / _SCAN, *pages)
        async with open_check(papers=papers, size=size) as dialog:
            # From the start, so that no code is on its way to its colour, and the light stands.
            dialog.host.animation_level = "none"
            await dialog.test_a_page(_SCAN)
            yield dialog


async def _asking(size: Size) -> str:
    async with open_check(papers=papers_of(1, 2), size=size) as dialog:
        await dialog.wait_to_see("What do you want to test?")
        return await photograph(dialog.desk)


async def _asking_for_pdfs(size: Size) -> str:
    async with open_check(papers=papers_of(1, 2, 3), size=size) as dialog:
        await dialog.wait_to_see("All the new PDFs")
        await dialog.press("down")
        await dialog.wait_to_see("Shard 3")
        return await photograph(dialog.desk)


def _page(
    words: str, *pages: tuple[Path, int], backup_pages: int = 10
) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with _page_tested(size, *pages, backup_pages=backup_pages) as dialog:
            await dialog.wait_to_see(words)
            return await photograph(dialog.desk)

    return take


def _answered(answer: PageTest, backup_pages: int = 10) -> Callable[[Size], Awaitable[str]]:
    """The dialog after a scan with this in it, which no small PDF of the tests has."""

    async def take(size: Size) -> str:
        with mock.patch.object(check_dialog, "check_page", lambda _scan, _request: answer):
            return await _page(answer.title, (BACKUP, 1), backup_pages=backup_pages)(size)

    return take


async def _reading(size: Size) -> str:
    go_on = threading.Event()

    def held(_scan: Path, _request: object) -> PageTest:
        wait_for_the_test(go_on, "the test of the page")
        return _BAD

    with mock.patch.object(check_dialog, "check_page", held):
        async with _page_tested(size, (BACKUP, 3)) as dialog:
            await dialog.wait_to_see("Testing the page", "esc stop")
            picture = await photograph(dialog.desk, at_work=["check"])
            # The answer must not come when the dialog is already on its way out.
            go_on.set()
            await dialog.wait_to_see(_BAD.title)
            return picture


async def _pdfs(
    words: str, error: Exception | None, size: Size, sheets: tuple[int, ...] = (1, 2, 3)
) -> str:
    with Check.in_place_of_the_real_one() as check:
        check.error = error
        check.sheets = sheets[:2]
        async with open_check(papers=papers_of(*sheets), size=size) as dialog:
            dialog.host.animation_level = "none"
            await dialog.test_the_pdfs()
            await dialog.wait_to_see(words)
            return await photograph(dialog.desk)


async def _broken(size: Size) -> str:
    """PDFs that can't open the backup: the real test finds that one shard is too few."""

    async with open_check(lambda: saved_pdfs(sheets=1), papers=papers_of(1), size=size) as dialog:
        dialog.host.animation_level = "none"
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed", "It takes 2 shards")
        return await photograph(dialog.desk)


async def _testing(size: Size) -> str:
    with Check.in_place_of_the_real_one() as check:
        check.answer.clear()
        check.sheets = (1,)
        async with open_check(papers=papers_of(1, 2, 3), size=size) as dialog:
            # From the start, so that the light never moves.
            dialog.host.animation_level = "none"
            await dialog.test_the_pdfs()
            await dialog.wait_to_see("Testing the PDFs", "✓ Shard 1", "esc stop")
            picture = await photograph(dialog.desk, at_work=["check"])
            check.answer.set()
            await dialog.wait_to_see("The PDFs open the backup")
            return picture


_SEVERAL = _page(
    "Not all of this", (BACKUP, 2), (BACKUP, 3), (BACKUP, 4), (SHEET, 1), (OTHER_BACKUP, 1)
)
_BAD = PageTest(
    False,
    "This page is not good yet",
    "Scan it again, flat and sharp.",
    (StoryText("Backup, page 3 of 10", "7 of 9 codes read", "failed"),),
    (Paper("backup", 3, 10, 9, frozenset(range(9)) - {3, 7}, codes_in_all=90),),
)


def _many(pages: int, bad: tuple[int, ...]) -> PageTest:
    """A scan of a whole backup, in which a code is missing on some pages."""

    lines = [
        StoryText(f"Backup, page {at} of {pages}", "8 of 9 codes read", "failed") for at in bad
    ]
    lines.append(StoryText(f"{pages - len(bad)} others are good", "All codes read", "done"))
    papers = (
        Paper(
            "backup",
            at,
            pages,
            9,
            frozenset(range(8 if at in bad else 9)),
            codes_in_all=9 * pages,
        )
        for at in range(1, pages + 1)
    )
    title = f"{len(bad)} of {pages} not good yet"
    return PageTest(False, title, "Scan them again, flat and sharp.", tuple(lines), tuple(papers))


_TEN, _HUNDREDS = _many(10, (4,)), _many(335, (12, 118))
_NEEDS_PASSPHRASE = GeneratedRecoveryPassphraseRequired("Enter it")

PICTURES = [
    *(
        Picture("check-asking", size, _asking)
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    *(
        Picture("check-page-good", size, _page("This page is good", (BACKUP, 3)))
        for size in (USUAL_WINDOW, LARGE_WINDOW)
    ),
    *(
        Picture("check-pages-mixed", size, _SEVERAL)
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    *(
        Picture("check-page-bad", size, _answered(_BAD))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, DOUBLE_WINDOW)
    ),
    Picture("check-pages-ten", USUAL_WINDOW, _answered(_TEN)),
    *(
        Picture("check-pages-many", size, _answered(_HUNDREDS, 335))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("check-no-codes", USUAL_WINDOW, _page("No codes found", (_GUIDE, 1))),
    Picture("check-other-backup", USUAL_WINDOW, _page("not of the new PDFs", (OTHER_BACKUP, 1))),
    Picture("check-reading", USUAL_WINDOW, _reading),
    Picture("check-asking-pdfs", USUAL_WINDOW, _asking_for_pdfs),
    Picture("check-testing", USUAL_WINDOW, _testing),
    *(
        Picture("check-pdfs-good", size, partial(_pdfs, "The PDFs open the backup", None))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture(
        "check-pdfs-phrase",
        USUAL_WINDOW,
        partial(_pdfs, "The PDFs open the backup", None, sheets=()),
    ),
    Picture("check-pdfs-broken", USUAL_WINDOW, _broken),
    # The disk failed here, so this says nothing about the PDFs.
    Picture(
        "check-pdfs-failed", USUAL_WINDOW, partial(_pdfs, "The test failed", OSError("Not there"))
    ),
    Picture(
        "check-passphrase",
        USUAL_WINDOW,
        partial(_pdfs, "needs the passphrase", _NEEDS_PASSPHRASE, sheets=()),
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_looked_at(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
