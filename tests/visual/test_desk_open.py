"""Pictures of an opened backup: what is at its left, and what can stand in the way of a task."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from ethernity.tasks.backup_snapshot import BackupSource, OpenProblem, WayOn
from tests.support.desk_dialogs import Host
from tests.support.desk_open import (
    WRONG_PASSPHRASE,
    MadeUp,
    OpenBackupDesk,
    fingerprint_of,
    locked_snapshot,
    open_backup,
    open_snapshot,
    sheet,
)
from tests.support.desk_pictures import (
    ARCHIVE,
    LARGE,
    SECRET,
    SMALLEST,
    USUAL,
    Picture,
    Size,
    check_picture,
    photograph,
)
from tests.support.desk_restore import pictured_restore

PAGES = BackupSource("folder", (ARCHIVE / "backup-8d44f129",))
OTHER_SHEET = sheet(1, "Sheet 1 of another backup", fits=False, file="other.png")
WRONG_PAGE = OpenProblem(
    "SOURCE_PAGES_MISSING",
    "Some pages are missing",
    "8 of 9 codes found. The backup needs every page.",
    (WayOn("add_files", "Add a better scan"), WayOn("type_text", "Type its text")),
)

Take = Callable[[Size], Awaitable[str]]


@asynccontextmanager
async def _pictured(size: Size, *found: Any, **options: Any) -> AsyncIterator[OpenBackupDesk]:
    options = {"read": MadeUp(*found or [open_snapshot()]), "source": PAGES} | options
    host = Host()
    # From the start: a bar that moved once could still be on screen when the picture is taken.
    host.animation_level = "none"
    with TemporaryDirectory() as folder:
        async with open_backup(Path(folder).resolve(), size=size, host=host, **options) as opened:
            if opened.screen.opened.source is None:
                opened.screen.folder = ARCHIVE
            yield opened


def _shows(*words: str, found: Any = None, **options: Any) -> Take:
    async def take(size: Size) -> str:
        async with _pictured(size, *([found] if found else []), **options) as opened:
            await opened.wait_to_see(*words)
            return await photograph(opened.desk)

    return take


async def _ready_to_restore(size: Size) -> str:
    """The versions of a backup, with a folder to restore to that can be made."""

    async with pictured_restore(size, open_snapshot()) as desk:
        await desk.wait_to_see("newest you loaded", "Restore files  r")
        return await photograph(desk.desk)


async def _reading(size: Size) -> str:
    read = MadeUp(open_snapshot(), held=True)
    async with _pictured(size, read=read) as opened:
        await opened.wait_to_see("Reading the pages")
        try:
            return await photograph(opened.desk, at_work=["reading"])
        finally:
            read.end.set()


async def _wrong_passphrase(size: Size) -> str:
    wrong = locked_snapshot(problem=WRONG_PASSPHRASE)
    async with _pictured(size, locked_snapshot(), wrong) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase(SECRET)
        await opened.wait_to_see("This didn't open the backup", "esc close")
        return await photograph(opened.desk)


def _fingerprint(typed: str, words: str) -> Take:
    async def take(size: Size) -> str:
        async with _pictured(size, task="add_files") as opened:
            await opened.wait_to_see("Did you ever print")
            await opened.press("f")
            await opened.wait_to_see("Not checked yet.")
            await opened.type(typed)
            await opened.wait_to_see(words)
            return await photograph(opened.desk)

    return take


async def _pasting(size: Size) -> str:
    async with _pictured(size, source=None) as opened:
        await opened.press("t")
        await opened.wait_to_see("Type or paste the text")
        await opened.type("=== MAIN FRAME ===")
        return await photograph(opened.desk)


PICTURES = [
    *(
        Picture("open-nothing", size, _shows("Open a folder or files", source=None))
        for size in (USUAL, SMALLEST, LARGE)
    ),
    Picture("open-reading", USUAL, _reading),
    *(
        Picture("open-locked", size, _shows("sheet 2 or 3", found=locked_snapshot(sheet(1))))
        for size in (USUAL, LARGE)
    ),
    Picture(
        "open-wrong-sheet", USUAL, _shows("Not used", found=locked_snapshot(sheet(1), OTHER_SHEET))
    ),
    Picture(
        "open-wrong-page",
        USUAL,
        _shows("Type its text", found=locked_snapshot(phase="failed", problem=WRONG_PAGE)),
    ),
    Picture("open-wrong-passphrase", USUAL, _wrong_passphrase),
    *(Picture("open-versions", size, _ready_to_restore) for size in (USUAL, SMALLEST, LARGE)),
    *(
        Picture("open-question", size, _shows("Did you ever", "Not sure", task="add_files"))
        for size in (USUAL, SMALLEST, LARGE)
    ),
    Picture(
        "open-refused",
        USUAL,
        _shows(
            "Load signing-key sheets",
            found=open_snapshot(sealed=True),
            task="replace_recovery_docs",
        ),
    ),
    Picture("open-fingerprint", USUAL, _fingerprint(fingerprint_of(2)[:12], "12 of 64")),
    Picture("open-wrong-fingerprint", USUAL, _fingerprint("ab" * 32, "Enter lets you load it")),
    Picture("open-paste", USUAL, _pasting),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
