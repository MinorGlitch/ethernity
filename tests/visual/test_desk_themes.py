"""Pictures of two themes, a light and a dark one: Home, the runs, and the test of a page."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextlib import chdir
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.look import theme_of
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks import palettes
from ethernity.tasks.saved_defaults import load_saved_settings
from tests.support.desk import Desk, desk
from tests.support.desk_pictures import Picture, check_picture, photograph, pictured_run
from tests.support.desk_restore import PICTURED, pictured_restore
from tests.support.opened_backup import with_files
from tests.support.samples import MANY_FILES, USUAL_WINDOW, Size
from tests.support.screens import BACKUP, OTHER_BACKUP, open_check, papers_of, scan_of


async def _choose(opened: Desk, theme: str, *, still: bool = False) -> None:
    """Take a theme over, as Settings does when it is chosen there. ``still`` stops all movement."""

    settings = opened.tasks.settings.model_copy(deep=True)
    settings.set_setting_value("ui_theme", theme)
    if still:
        settings.set_setting_value("ui_no_animations", True)
    opened.app.apply_defaults(settings)
    wanted = theme_of(palettes.find(theme, Path("unused")))
    await opened.until(lambda: opened.app.current_theme == wanted, f"the theme {theme}")


def _home(theme: str) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
        # From the start: the logo could be on its way when the picture is taken.
        tasks.settings.set_setting_value("ui_no_animations", True)
        async with desk(size=size, tasks=tasks) as opened:
            await opened.until(lambda: opened.fan is not None, "the papers")
            await _choose(opened, theme)
            return await photograph(opened)

    return take


def _key_test(theme: str) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with pictured_run(size, every_step=True) as run:
            await _choose(run.desk, theme)
            await run.start()
            points = run.run.points
            await run.go_before(points[points.index("open") + 1])
            await run.wait_to_see("✓ 8 files")
            return await photograph(run.desk, at_work=["run"])

    return take


def _page_test(theme: str) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        with TemporaryDirectory() as folder, chdir(folder):
            scan_of(Path(folder) / "scan.pdf", (BACKUP, 2), (BACKUP, 3), (OTHER_BACKUP, 1))
            async with open_check(papers=papers_of(1, 2), size=size) as dialog:
                await _choose(dialog.desk, theme, still=True)
                await dialog.test_a_page("scan.pdf")
                await dialog.wait_to_see("Not all of this", "✓ Page 3")
                return await photograph(dialog.desk)

    return take


def _restore(theme: str, files: Mapping[str, int], ready: int) -> Callable[[Size], Awaitable[str]]:
    """A restore while the first ``ready`` files are back."""

    async def take(size: Size) -> str:
        async with pictured_restore(size, with_files(files)) as restore:
            await _choose(restore.desk, theme, still=True)
            await restore.start()
            restore.run.go_on_to(f"written {ready}")
            await restore.desk.until(lambda: restore.papers.done == ready, "the files")
            return await photograph(restore.desk, at_work=["run"])

    return take


PICTURES = [
    Picture(f"theme-{theme}-{name}", USUAL_WINDOW, take(theme))
    for theme in ("catppuccin-latte", "nord")
    for name, take in (
        ("home", _home),
        ("key-test", _key_test),
        ("page-test", _page_test),
        ("restoring", partial(_restore, files=PICTURED, ready=1)),
        ("large-restoring", partial(_restore, files=MANY_FILES, ready=172)),
    )
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
