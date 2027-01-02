"""Pictures of two themes, a light and a dark one: Home, the runs, and the test of a page."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import chdir
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.app.desk import palettes
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.look import theme_of
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import Desk, desk
from tests.support.opened_backup import with_files
from tests.support.samples import MANY_FILES
from tests.support.screens import BACKUP, OTHER_BACKUP, open_check, papers_of, scan_of
from tests.support.snapshots import Scene
from tests.visual.setup import PICTURED, pictured_restore, pictured_run, select_scan

LIGHT, DARK = "catppuccin-latte", "nord"


async def _choose(opened: Desk, theme: str, *, still: bool = False) -> None:
    """Take a theme over, as Settings does when it is chosen there. ``still`` stops all movement."""

    settings = opened.tasks.settings.model_copy(deep=True)
    settings.set_setting_value("ui_theme", theme)
    if still:
        settings.set_setting_value("ui_no_animations", True)
    opened.app.apply_defaults(settings)
    wanted = theme_of(palettes.find(theme, Path("unused")))
    await opened.until(lambda: opened.app.current_theme == wanted, f"the theme {theme}")


async def _both(scene: Scene, opened: Desk, *, running: bool = False) -> list[str]:
    held = ["run"] if running else []
    light = await scene.capture(opened, at_work=held)
    await _choose(opened, DARK)
    return light + await scene.capture(opened, at_work=held)


async def _home(scene: Scene) -> list[str]:
    tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
    # From the start: the logo could be on its way when the picture is taken.
    tasks.settings.set_setting_value("ui_no_animations", True)
    async with desk(size=scene.size, tasks=tasks) as opened:
        await opened.until(lambda: opened.fan is not None, "the papers")
        await _choose(opened, LIGHT)
        return await _both(scene, opened)


async def _key_test(scene: Scene) -> list[str]:
    async with pictured_run(scene.size, every_step=True) as run:
        await _choose(run.desk, LIGHT)
        await run.start()
        points = run.run.points
        await run.go_before(points[points.index("open") + 1])
        await run.wait_to_see("✓ 8 files")
        return await _both(scene, run.desk, running=True)


async def _page_test(scene: Scene) -> list[str]:
    with TemporaryDirectory() as folder, chdir(folder):
        scan = Path(folder) / "scan.pdf"
        scan_of(scan, (BACKUP, 2), (BACKUP, 3), (OTHER_BACKUP, 1))
        async with open_check(papers=papers_of(1, 2), size=scene.size) as dialog:
            await _choose(dialog.desk, LIGHT, still=True)
            await select_scan(dialog, scan)
            await dialog.wait_to_see("Not all of this", "✓ Page 3")
            return await _both(scene, dialog.desk)


async def _restore(scene: Scene, files: Mapping[str, int], ready: int) -> list[str]:
    """A restore while the first ``ready`` files are back."""
    async with pictured_restore(
        scene.size, with_files(files), progress_only=ready if files is MANY_FILES else None
    ) as restore:
        await _choose(restore.desk, LIGHT, still=True)
        await restore.start()
        restore.run.go_on_to(f"written {ready}")
        await restore.desk.until(lambda: restore.papers.done == ready, "the files")
        return await _both(scene, restore.desk, running=True)


SCENES = [
    Scene(f"theme-{LIGHT}-{name}", take, then=(f"theme-{DARK}-{name}",))
    for name, take in (
        ("home", _home),
        ("key-test", _key_test),
        ("page-test", _page_test),
        ("restoring", partial(_restore, files=PICTURED, ready=1)),
        ("large-restoring", partial(_restore, files=MANY_FILES, ready=172)),
    )
]
