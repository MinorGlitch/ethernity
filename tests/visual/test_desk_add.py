"""Pictures of Add files: the files and the question, what is in the way, the options, the run."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.add_facts import UpdateFolderCheck, check_update_folder
from ethernity.formats.extension_mode import UpdateMode
from tests.support.opened_backup import fingerprint_of
from tests.support.pictures import Picture, check_picture, photograph
from tests.support.samples import ARCHIVE, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.update_tasks import (
    AddDesk,
    backup_with_updates,
    open_add,
    saved_without_sheets,
    update_saved_at_once,
)

PAGES = BackupSource("folder", (ARCHIVE / "backup-8d44f129",))
TAX, FAMILY = "2026-tax-return.pdf", "new-family-photos-and-records"
OPENED = backup_with_updates(update_mode=UpdateMode.CUMULATIVE)

Take = Callable[[Size], Awaitable[str]]


def _new_folder(folder: Path) -> UpdateFolderCheck:
    """The place in the pictures is on no disk, and the update can go there."""
    return UpdateFolderCheck()


def _folder_that_exists(folder: Path) -> UpdateFolderCheck:
    found = check_update_folder(Path.cwd(), look=lambda paths: tuple(paths))
    return UpdateFolderCheck(found.issue, (folder,))


def _some_files(folder: Path) -> tuple[Path, Path]:
    """A file and a folder with seven more, 59.8 KB together."""

    records = folder / "records"
    (records / FAMILY).mkdir(parents=True)
    (records / TAX).write_bytes(bytes(18_600))
    for number, size in enumerate((9_000, 8_200, 7_000, 6_000, 5_000, 4_000, 2_000)):
        (records / FAMILY / f"{number}.jpg").write_bytes(bytes(size))
    return records / TAX, records / FAMILY


@asynccontextmanager
async def _pictured(
    size: Size,
    *,
    run: Callable[..., Any] = update_saved_at_once,
    gone: bool = False,
    **options: Any,
) -> AsyncIterator[AddDesk]:
    options = {"source": PAGES, "check_folder": _new_folder} | options
    with TemporaryDirectory() as name:
        folder = Path(name).resolve()
        added = _some_files(folder)
        if gone:
            added[0].unlink()
        made = folder / "made"
        async with open_add(
            folder,
            OPENED,
            added=added,
            animated=False,
            run=partial(_run_in, run, made),
            size=size,
            **options,
        ) as desk:
            yield desk


def _run_in(run: Callable[..., Any], folder: Path, state: Any) -> Any:
    return run(state, folder)


async def _match_fingerprint(desk: AddDesk) -> None:
    """Answer the question with the fingerprint that was written down."""

    await desk.wait_to_see("Did you ever print")
    await desk.press("f")
    await desk.wait_to_see("Not checked yet.")
    await desk.type(fingerprint_of(2))
    await desk.press("enter")
    await desk.back()


def _question(*words: str, **options: Any) -> Take:
    async def take(size: Size) -> str:
        async with _pictured(size, **options) as desk:
            await desk.wait_to_see("Did you ever print", *words)
            return await photograph(desk.desk)

    return take


def _answered(*words: str, **options: Any) -> Take:
    async def take(size: Size) -> str:
        async with _pictured(size, **options) as desk:
            await desk.say_newest()
            await desk.wait_to_see(*words)
            return await photograph(desk.desk)

    return take


async def _options(size: Size) -> str:
    async with _pictured(size) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.options()
        return await photograph(desk.desk)


async def _confirm(size: Size) -> str:
    async with _pictured(size) as desk:
        await desk.say_newest()
        await desk.last_look()
        return await photograph(desk.desk)


async def _done(size: Size) -> str:
    async with _pictured(size) as desk:
        await _match_fingerprint(desk)
        await desk.run("Update 03 is ready")
        return await photograph(desk.desk)


async def _stale(size: Size) -> str:
    async with _pictured(size) as desk:
        await desk.say_newest()
        await desk.run("Update 03 is ready", "Made on your word")
        return await photograph(desk.desk)


async def _partly(size: Size) -> str:
    async with _pictured(size, run=saved_without_sheets) as desk:
        await _match_fingerprint(desk)
        await desk.wait_to_see("Review pages  r")
        await desk.click("none")
        await desk.press("right")
        await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is saved")
        return await photograph(desk.desk)


_ALL, _TWO = (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW), (USUAL_WINDOW, LARGE_WINDOW)
PICTURES = [
    *(Picture("add-unconfirmed", size, _question("1 question left")) for size in _ALL),
    *(Picture("add-answered", size, _answered("Review pages  r")) for size in _ALL),
    *(
        Picture("gone-add", size, _answered("1 file is gone", "Leave it out  x", gone=True))
        for size in _TWO
    ),
    *(
        Picture(
            "save-update-exists",
            size,
            _question("Load it first  r", check_folder=_folder_that_exists),
        )
        for size in _TWO
    ),
    *(Picture("options-add", size, _options) for size in _TWO),
    *(Picture("add-confirm", size, _confirm) for size in _TWO),
    *(Picture("add-done", size, _done) for size in _ALL),
    Picture("done-stale", USUAL_WINDOW, _stale),
    *(Picture("partly-done", size, _partly) for size in _ALL),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
