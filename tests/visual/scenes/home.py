"""Pictures of Home, the question before quitting, the picker, and a window that is too small."""

from __future__ import annotations

from pathlib import Path

from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.file_rows import FolderListing, list_folder
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import desk
from tests.support.opened_backup import MadeUp, open_backup, open_snapshot
from tests.support.samples import (
    DOUBLE_WINDOW,
    LARGE_WINDOW,
    SECRET,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
)
from tests.support.snapshots import Scene, Take
from tests.visual.setup import home_with


def _tasks(*, holding: bool) -> TaskModels:
    tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
    if holding:
        tasks.backup.input_paths = [Path(f"/visual-fixtures/{n}.pdf") for n in range(8)]
        tasks.backup.passphrase = SECRET
    return tasks


def _home(*keys: str, holding: bool = False) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with desk(size=scene.size, tasks=_tasks(holding=holding)) as opened:
            await opened.until(lambda: opened.fan is not None, "the papers")
            await opened.press(*keys)
            return await scene.capture(opened)

    return take


async def _question(scene: Scene) -> list[str]:
    async with desk(size=scene.size, tasks=_tasks(holding=True)) as opened:
        await opened.until(lambda: opened.fan is not None, "the papers")
        await opened.press("q")
        await opened.until(lambda: opened.sees("Quit and lose this?"), "the question")
        return await scene.capture(opened)


async def _too_small(scene: Scene) -> list[str]:
    async with desk(size=scene.size) as opened:
        await opened.until(lambda: opened.sees("Make the window larger"), "the message")
        return await scene.capture(opened)


_NEARBY = {
    "backup-8d44f129-update-03/update.pdf": 9_000,
    "backup-8d44f129/main.pdf": 9_000,
    "scans-from-march/page-1.png": 9_000,
    "house-inventory.csv": 7_700,
}
_ORIGINAL = "backup-8d44f129"


def _with_original_locked(folder: Path) -> FolderListing:
    if folder.name == _ORIGINAL:
        return FolderListing(problem="unreadable")
    return list_folder(folder)


async def _picker(scene: Scene) -> list[str]:
    with home_with(_NEARBY) as records:
        loaded = BackupSource("folder", (records / _ORIGINAL,))
        read = MadeUp(open_snapshot())
        async with open_backup(
            records, task="add_files", read=read, source=loaded, size=scene.size
        ) as opened:
            await opened.wait_to_see("Yes, load it")
            await opened.press("y")
            await opened.wait_to_see("Load the newer update", "loaded")
            return await scene.capture(opened.desk)


async def _wrong_folder(scene: Scene) -> list[str]:
    with home_with(_NEARBY) as records:
        async with open_backup(
            records, read_folder=_with_original_locked, size=scene.size
        ) as opened:
            await opened.press("o")
            await opened.wait_to_see("Open a backup", "scans-from-march")
            await opened.press("home", "right")
            await opened.wait_to_see("can't be opened")
            return await scene.capture(opened.desk)


SCENES = [
    Scene("home", _home(), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW, DOUBLE_WINDOW)),
    Scene("home-held", _home("down", holding=True)),
    Scene("quit", _question),
    Scene("picker", _picker),
    Scene("wrong-folder", _wrong_folder),
    Scene("too-small", _too_small, ((115, 34),)),
    Scene("too-small", _too_small, ((116, 33),)),
]
