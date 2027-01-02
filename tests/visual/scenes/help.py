"""Pictures of the help."""

from __future__ import annotations

from unittest import mock

from tests.support.desk import Desk, desk
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.snapshots import Scene
from tests.visual.setup import pictured_restore


async def _help(scene: Scene, opened: Desk, way_out: str) -> list[str]:
    with mock.patch("ethernity.app.desk.help.get_ethernity_version", return_value="9.8.7"):
        await opened.press("question_mark")
        await opened.until(
            lambda: opened.shows_help and opened.sees("Ethernity 9.8.7", way_out), "the help"
        )
        return await scene.capture(opened)


async def _over_home(scene: Scene) -> list[str]:
    async with desk(size=scene.size) as opened:
        return await _help(scene, opened, "esc home")


async def _over_new_backup(scene: Scene) -> list[str]:
    async with desk(size=scene.size) as opened:
        await opened.open_new_backup()
        return await _help(scene, opened, "esc back")


async def _over_restore(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size) as restore:
        await restore.wait_to_see("Restore files  r", "? help")
        return await _help(scene, restore.desk, "esc back")


SCENES = [
    Scene("help", _over_home, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("help-new", _over_new_backup),
    Scene("help-restore", _over_restore, (SMALLEST_WINDOW,)),
]
