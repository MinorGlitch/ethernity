"""Pictures of the dialog that tests a printed page, or all the new PDFs."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, chdir
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ethernity.tasks.recovery_check import GeneratedRecoveryPassphraseRequired
from tests.support.desk_check import (
    BACKUP,
    OTHER_BACKUP,
    SHEET,
    Check,
    OpenCheck,
    open_check,
    scan_of,
)
from tests.support.desk_pictures import (
    LARGE,
    SMALLEST,
    USUAL,
    Picture,
    Size,
    check_picture,
    photograph,
)

_SCAN = "scan-of-monday.pdf"


@asynccontextmanager
async def _page_tested(size: Size, *pages: tuple[Path, int]) -> AsyncIterator[OpenCheck]:
    """The dialog after a scan of these pages was picked."""

    with TemporaryDirectory() as folder, chdir(folder):
        scan_of(Path(folder) / _SCAN, *pages)
        async with open_check(size=size) as dialog:
            await dialog.test_a_page(_SCAN)
            yield dialog


async def _asking(size: Size) -> str:
    async with open_check(size=size) as dialog:
        await dialog.wait_to_see("What do you want to test?")
        return await photograph(dialog.desk)


def _page(words: str, *pages: tuple[Path, int]) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with _page_tested(size, *pages) as dialog:
            await dialog.wait_to_see(words)
            return await photograph(dialog.desk)

    return take


async def _pdfs(words: str, error: Exception | None, size: Size) -> str:
    with Check.in_place_of_the_real_one() as check:
        check.error = error
        async with open_check(size=size) as dialog:
            await dialog.test_the_pdfs()
            await dialog.wait_to_see(words)
            return await photograph(dialog.desk)


async def _testing(size: Size) -> str:
    with Check.in_place_of_the_real_one() as check:
        check.answer.clear()
        async with open_check(size=size) as dialog:
            # From the start, so that the bar never moves.
            dialog.desk.app.animation_level = "none"
            await dialog.test_the_pdfs()
            await dialog.wait_to_see("Testing the PDFs", "esc stop")
            picture = await photograph(dialog.desk, at_work=["check"])
            check.answer.set()
            return picture


_SEVERAL = _page(
    "Not all of this", (BACKUP, 1), (BACKUP, 2), (BACKUP, 10), (SHEET, 1), (OTHER_BACKUP, 1)
)
_NEEDS_PASSPHRASE = GeneratedRecoveryPassphraseRequired("Enter it")

PICTURES = [
    *(Picture("check-asking", size, _asking) for size in (USUAL, SMALLEST, LARGE)),
    *(
        Picture("check-page-good", size, _page("This page is good", (BACKUP, 3)))
        for size in (USUAL, LARGE)
    ),
    *(Picture("check-pages-mixed", size, _SEVERAL) for size in (USUAL, SMALLEST, LARGE)),
    Picture("check-testing", USUAL, _testing),
    Picture("check-pdfs-good", USUAL, partial(_pdfs, "The PDFs open the backup", None)),
    Picture("check-pdfs-failed", USUAL, partial(_pdfs, "The test failed", OSError("Not there"))),
    Picture("check-passphrase", USUAL, partial(_pdfs, "needs the passphrase", _NEEDS_PASSPHRASE)),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_looked_at(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
