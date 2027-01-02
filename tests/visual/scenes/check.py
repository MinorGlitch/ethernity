"""Pictures of the dialog that tests a printed page, or all the new PDFs."""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, chdir
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryPassphraseRequired
from ethernity.app.desk.printing.page_test import PageTest, TestedPaper as Paper
from ethernity.app.desk.screens import check_dialog
from tests.support.desk import Host
from tests.support.samples import DOUBLE_WINDOW, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.screens import (
    BACKUP,
    OTHER_BACKUP,
    Check,
    OpenCheck,
    open_check,
    papers_of,
    saved_pdfs,
    scan_of,
)
from tests.support.snapshots import Scene, Take
from tests.support.waiting import wait_for_the_test
from tests.visual.setup import select_scan

_SCAN = "scan-of-monday.pdf"


@asynccontextmanager
async def page_dialog(size: Size, backup_pages: int = 10) -> AsyncIterator[OpenCheck]:
    """Prepare a file for the picker. Most scenes supply the result directly."""

    papers = papers_of(1, 2)
    papers = replace(papers, backup=replace(papers.backup, pages=backup_pages))
    with TemporaryDirectory() as folder, chdir(folder):
        (Path(folder) / _SCAN).touch()
        async with open_check(host=Host(), papers=papers, size=size) as dialog:
            # From the start, so that no code is on its way to its colour, and the light stands.
            dialog.host.animation_level = "none"
            yield dialog


async def _asking(scene: Scene) -> list[str]:
    async with open_check(host=Host(), papers=papers_of(1, 2), size=scene.size) as dialog:
        await dialog.wait_to_see("What do you want to test?")
        return await scene.capture(dialog.desk)


async def _asking_for_pdfs(scene: Scene) -> list[str]:
    async with open_check(host=Host(), papers=papers_of(1, 2, 3), size=scene.size) as dialog:
        await dialog.wait_to_see("All the new PDFs")
        await dialog.press("down")
        await dialog.wait_to_see("Shard 3")
        return await scene.capture(dialog.desk)


async def show_scan(dialog: OpenCheck, answer: PageTest) -> None:
    with mock.patch.object(check_dialog, "check_page", return_value=answer):
        await select_scan(dialog, Path.cwd() / _SCAN)
        await dialog.wait_to_see(answer.title)


def _answered(answer: PageTest, backup_pages: int = 10) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with page_dialog(scene.size, backup_pages) as dialog:
            await show_scan(dialog, answer)
            return await scene.capture(dialog.desk)

    return take


def _scanned(document: Path, words: str) -> Take:
    """Keep the real guidance for scans with no codes or a different backup ID."""

    async def take(scene: Scene) -> list[str]:
        async with page_dialog(scene.size) as dialog:
            scan = Path.cwd() / _SCAN
            scan_of(scan, (document, 1))
            await select_scan(dialog, scan)
            await dialog.wait_to_see(words)
            return await scene.capture(dialog.desk)

    return take


async def _reading(scene: Scene) -> list[str]:
    go_on = threading.Event()

    def held(_scan: Path, _request: object) -> PageTest:
        wait_for_the_test(go_on, "the test of the page")
        return _BAD

    with mock.patch.object(check_dialog, "check_page", held):
        async with page_dialog(scene.size) as dialog:
            try:
                await select_scan(dialog, Path.cwd() / _SCAN)
                await dialog.wait_to_see("Testing the page", "esc stop")
                picture = await scene.capture(dialog.desk, at_work=["check"])
            finally:
                go_on.set()
            await dialog.wait_to_see(_BAD.title)
            return picture


async def _pdfs(
    words: str, error: Exception | None, scene: Scene, sheets: tuple[int, ...] = (1, 2, 3)
) -> list[str]:
    with Check.in_place_of_the_real_one() as check:
        check.error = error
        check.sheets = sheets[:2]
        async with open_check(host=Host(), papers=papers_of(*sheets), size=scene.size) as dialog:
            dialog.host.animation_level = "none"
            await dialog.test_the_pdfs()
            await dialog.wait_to_see(words)
            return await scene.capture(dialog.desk)


async def _broken(scene: Scene) -> list[str]:
    """PDFs that can't open the backup: the real test finds that one shard is too few."""

    async with open_check(
        lambda: saved_pdfs(sheets=1), host=Host(), papers=papers_of(1), size=scene.size
    ) as dialog:
        dialog.host.animation_level = "none"
        await dialog.test_the_pdfs()
        await dialog.wait_to_see("The test failed", "It takes 2 shards")
        return await scene.capture(dialog.desk)


async def _testing(scene: Scene) -> list[str]:
    with Check.in_place_of_the_real_one() as check:
        check.sheets = (1,)
        async with open_check(host=Host(), papers=papers_of(1, 2, 3), size=scene.size) as dialog:
            # From the start, so that the light never moves.
            dialog.host.animation_level = "none"
            with check.held():
                await dialog.test_the_pdfs()
                await dialog.wait_to_see("Testing the PDFs", "✓ Shard 1", "esc stop")
                picture = await scene.capture(dialog.desk, at_work=["check"])
            await dialog.wait_to_see("The PDFs open the backup")
            return picture


def _mixed(*good: Paper) -> PageTest:
    return PageTest(
        False,
        "Not all of this is of the new PDFs",
        "The new PDFs have another ID. "
        "Paper like this comes from an earlier backup, or from another one.",
        (
            StoryText("Backup page", "Its ID is 0522006797413275", "failed"),
            StoryText(f"{len(good)} others are good", "All codes read", "done"),
        ),
        (*good, Paper("backup", codes=3, read=frozenset(range(3)), fault="another")),
    )


def _good_page(number: int) -> Paper:
    return Paper("backup", number, 10, 9, frozenset(range(9)), codes_in_all=82)


THEMED_SCAN = _mixed(_good_page(2), _good_page(3))
_SEVERAL = _mixed(
    _good_page(2), _good_page(3), _good_page(4), Paper("sheet", 1, 3, read=frozenset({0}))
)
_GOOD = PageTest(
    True,
    "This page is good",
    "It belongs to this backup.",
    (StoryText("Backup, page 3 of 10", "All 9 codes read", "done"),),
    (_good_page(3),),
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

SCENES = [
    Scene("check-asking", _asking, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("check-page-good", _answered(_GOOD), (USUAL_WINDOW, LARGE_WINDOW)),
    Scene("check-pages-mixed", _answered(_SEVERAL), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("check-page-bad", _answered(_BAD), (USUAL_WINDOW, SMALLEST_WINDOW, DOUBLE_WINDOW)),
    Scene("check-pages-ten", _answered(_TEN)),
    Scene("check-pages-many", _answered(_HUNDREDS, 335), (USUAL_WINDOW, SMALLEST_WINDOW)),
    Scene("check-no-codes", _scanned(BACKUP.with_name("recovery_document.pdf"), "No codes found")),
    Scene("check-other-backup", _scanned(OTHER_BACKUP, "not of the new PDFs")),
    Scene("check-reading", _reading),
    Scene("check-asking-pdfs", _asking_for_pdfs),
    Scene("check-testing", _testing),
    Scene(
        "check-pdfs-good",
        partial(_pdfs, "The PDFs open the backup", None),
        (USUAL_WINDOW, SMALLEST_WINDOW),
    ),
    Scene("check-pdfs-phrase", partial(_pdfs, "The PDFs open the backup", None, sheets=())),
    Scene("check-pdfs-broken", _broken),
    # The disk failed here, so this says nothing about the PDFs.
    Scene("check-pdfs-failed", partial(_pdfs, "The test failed", OSError("Not there"))),
    Scene("check-passphrase", partial(_pdfs, "needs the passphrase", _NEEDS_PASSPHRASE, sheets=())),
]
