"""Pictures of Add files: the files and the question, what is in the way, the options, the run."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.add_facts import UpdateFolderCheck, check_update_folder
from ethernity.formats.extension_mode import UpdateMode
from tests.support.desk import ScreenHost
from tests.support.opened_backup import fingerprint_of
from tests.support.samples import ARCHIVE, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.snapshots import Scene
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
        async with open_add(
            folder,
            OPENED,
            added=added,
            animated=False,
            host=ScreenHost(),
            run=partial(run, folder=folder / "made"),
            size=size,
            **options,
        ) as desk:
            yield desk


async def _question(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.wait_to_see("Did you ever print", "1 question left")
        images = await scene.capture(desk.desk)
        await desk.desk.resize(*scene.size)
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        return images + await scene.capture(desk.desk)


async def _gone(scene: Scene) -> list[str]:
    async with _pictured(scene.size, gone=True) as desk:
        await desk.say_newest()
        await desk.wait_to_see("1 file is gone", "Leave it out  x")
        return await scene.capture(desk.desk)


async def _existing(scene: Scene) -> list[str]:
    async with _pictured(scene.size, check_folder=_folder_that_exists) as desk:
        await desk.wait_to_see("Did you ever print", "Load it first  r")
        return await scene.capture(desk.desk)


async def _options(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.say_newest()
        await desk.wait_to_see("Review pages  r")
        await desk.options()
        return await scene.capture(desk.desk)


async def _confirm(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.say_newest()
        await desk.last_look()
        return await scene.capture(desk.desk)


async def _done(scene: Scene) -> list[str]:
    async with _pictured(scene.size, expected_newest=fingerprint_of(2)) as desk:
        await desk.wait_to_see("Review pages  r")
        await desk.run("Update 03 is ready")
        return await scene.capture(desk.desk)


async def _stale(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.say_newest()
        await desk.run("Update 03 is ready", "Made on your word")
        return await scene.capture(desk.desk)


async def _partly(scene: Scene) -> list[str]:
    async with _pictured(
        scene.size, run=saved_without_sheets, expected_newest=fingerprint_of(2)
    ) as desk:
        await desk.wait_to_see("Review pages  r", "none")
        await desk.click("none")
        await desk.press("right")
        await desk.wait_to_see("5 PDFs, 10 pages")
        await desk.run("Update 03 is saved")
        return await scene.capture(desk.desk)


_ALL, _TWO = (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW), (USUAL_WINDOW, LARGE_WINDOW)
SCENES = [
    Scene("add-unconfirmed", _question, _ALL, then=("add-answered",)),
    Scene("gone-add", _gone, _TWO),
    Scene("save-update-exists", _existing, _TWO),
    Scene("options-add", _options, _TWO),
    Scene("add-confirm", _confirm, _TWO),
    Scene("add-done", _done, _ALL),
    Scene("done-stale", _stale),
    Scene("partly-done", _partly, _ALL),
]
