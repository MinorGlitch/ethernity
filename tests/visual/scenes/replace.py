"""Pictures of Replace sheets on an opened backup."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.replace_facts import check_new_sheets_folder
from ethernity.jobs.shared.issues import JobIssue
from tests.support.desk import ScreenHost
from tests.support.samples import ARCHIVE, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.snapshots import Scene
from tests.support.update_tasks import NEW_SHARDS_FOLDER, ReplaceDesk, open_replace

PAGES = BackupSource("folder", (ARCHIVE / "backup-8d44f129",))
TEXT = BackupSource("text_file", (ARCHIVE / "backup-8d44f129.txt",))


def _new_folder(_path: Path) -> JobIssue | None:
    """The place in the pictures is on no disk, and the sheets can go there."""
    return None


def _folder_that_exists(_path: Path) -> JobIssue | None:
    return check_new_sheets_folder(Path.cwd())


@asynccontextmanager
async def _pictured(size: Size, **options: Any) -> AsyncIterator[ReplaceDesk]:
    host = ScreenHost()
    # From the start: a bar that moved once could still be on screen when the picture is taken.
    host.animation_level = "none"
    options = {"source": PAGES, "check_folder": _new_folder} | options
    with TemporaryDirectory() as folder:
        # The pages are counted by ``made_up_shard_count``: one for each sheet.
        async with open_replace(Path(folder).resolve(), size=size, host=host, **options) as desk:
            yield desk


async def _ready(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.wait_to_see("3 PDFs, 3 pages", "Review pages  r")
        return await scene.capture(desk.desk)


async def _exists(scene: Scene) -> list[str]:
    async with _pictured(scene.size, check_folder=_folder_that_exists) as desk:
        await desk.wait_to_see("Already here", NEW_SHARDS_FOLDER, "Change folder  w")
        return await scene.capture(desk.desk)


async def _options(scene: Scene) -> list[str]:
    async with _pictured(scene.size, source=TEXT) as desk:
        await desk.wait_to_see("3 PDFs, 3 pages", "Read from: a text file")
        await desk.options()
        return await scene.capture(desk.desk)


async def _confirm(scene: Scene) -> list[str]:
    async with _pictured(scene.size) as desk:
        await desk.last_look()
        return await scene.capture(desk.desk)


SCENES = [
    Scene("replace", _ready, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("save-exists", _exists, (USUAL_WINDOW, LARGE_WINDOW)),
    Scene("options-replace", _options, (USUAL_WINDOW, LARGE_WINDOW)),
    Scene("replace-confirm", _confirm),
]
