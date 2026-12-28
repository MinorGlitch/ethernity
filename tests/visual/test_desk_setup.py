"""Pictures of the first setup: its three questions, and what their answers change."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from unittest import mock

import pytest

from tests.support.desk_pictures import (
    DOUBLE_WINDOW,
    LARGE_WINDOW,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    Picture,
    Size,
    check_picture,
    home_with,
    photograph,
)
from tests.support.desk_setup import DESIGN, PAPER, SHEETS, NewComputer, see


def _after(*keys: str, sees: str) -> Callable[[Size], Awaitable[str]]:
    """The setup of a new user who pressed these keys. The page counts are made up."""

    async def take(size: Size) -> str:
        with home_with({}) as records:
            folder = {"XDG_CONFIG_HOME": str(records.parent / "settings")}
            with mock.patch.dict(os.environ, folder):
                async with NewComputer().start(size) as opened:
                    await see(opened, PAPER)
                    await opened.press(*keys)
                    await see(opened, sees)
                    return await photograph(opened)

    return take


EVERY_SIZE = (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW, DOUBLE_WINDOW)
PICTURES = [
    *(Picture("setup-paper", size, _after(sees=PAPER)) for size in EVERY_SIZE),
    Picture("setup-paper-letter", USUAL_WINDOW, _after("down", sees="Use Letter")),
    *(
        Picture("setup-paper-a5", size, _after("down", "down", sees="Use A5"))
        for size in EVERY_SIZE
    ),
    *(Picture("setup-design", size, _after("enter", sees=DESIGN)) for size in EVERY_SIZE),
    Picture("setup-design-forge", USUAL_WINDOW, _after("enter", "down", "down", sees="Use Forge")),
    Picture("setup-design-on-a5", USUAL_WINDOW, _after("down", "down", "enter", sees=DESIGN)),
    *(Picture("setup-sheets", size, _after("enter", "enter", sees=SHEETS)) for size in EVERY_SIZE),
    *(
        Picture("setup-sheets-5", size, _after("enter", "enter", "down", sees="any 3 of 5"))
        for size in EVERY_SIZE
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_desk_setup_picture(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
