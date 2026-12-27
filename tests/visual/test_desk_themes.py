"""Pictures of two themes, a light and a dark one: Home, and a run that tests the key."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.look import theme_of
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks import palettes
from ethernity.tasks.saved_defaults import load_saved_settings
from tests.support.desk import Desk, desk
from tests.support.desk_pictures import (
    USUAL,
    Picture,
    Size,
    check_picture,
    photograph,
    pictured_run,
)


async def _choose(opened: Desk, theme: str) -> None:
    """Take a theme over, as Settings does when it is chosen there."""

    settings = opened.tasks.settings.model_copy(deep=True)
    settings.set_setting_value("ui_theme", theme)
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


PICTURES = [
    Picture(f"theme-{theme}-{name}", USUAL, take(theme))
    for theme in ("catppuccin-latte", "nord")
    for name, take in (("home", _home), ("key-test", _key_test))
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
