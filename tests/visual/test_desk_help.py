"""Pictures of the help."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest import mock

import pytest

from tests.support.desk import Desk, desk
from tests.support.desk_pictures import Picture, check_picture, photograph
from tests.support.desk_restore import pictured_restore
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size

Take = Callable[[Size], Awaitable[str]]


async def _help(opened: Desk, way_out: str) -> str:
    with mock.patch("ethernity.app.desk.help.get_ethernity_version", return_value="9.8.7"):
        await opened.press("question_mark")
        await opened.until(
            lambda: opened.shows_help and opened.sees("Ethernity 9.8.7", way_out), "the help"
        )
        return await photograph(opened)


async def _over_home(size: Size) -> str:
    async with desk(size=size) as opened:
        return await _help(opened, "esc home")


async def _over_new_backup(size: Size) -> str:
    async with desk(size=size) as opened:
        await opened.open_new_backup()
        return await _help(opened, "esc back")


async def _over_restore(size: Size) -> str:
    async with pictured_restore(size) as restore:
        await restore.wait_to_see("Restore files  r", "? help")
        return await _help(restore.desk, "esc back")


PICTURES = [
    *(Picture("help", size, _over_home) for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Picture("help-new", USUAL_WINDOW, _over_new_backup),
    Picture("help-restore", SMALLEST_WINDOW, _over_restore),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
