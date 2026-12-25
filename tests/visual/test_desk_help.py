"""Pictures of the help."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest import mock

import pytest

from tests.support.desk import desk
from tests.support.desk_pictures import (
    LARGE,
    SMALLEST,
    USUAL,
    Picture,
    Size,
    check_picture,
    photograph,
)


def _help(*keys: str, wait: str) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        with mock.patch("ethernity.app.desk.help.get_ethernity_version", return_value="9.8.7"):
            async with desk(size=size) as opened:
                await opened.press("question_mark")
                await opened.until(lambda: opened.sees("Your files, encrypted"), "the help")
                await opened.press(*keys)
                await opened.until(lambda: opened.sees(wait), wait)
                return await photograph(opened)

    return take


PICTURES = [
    *(
        Picture("help", size, _help(wait="Your files, encrypted"))
        for size in (USUAL, SMALLEST, LARGE)
    ),
    Picture("help-keys", USUAL, _help("pagedown", wait="ctrl+c")),
    Picture("help-end", USUAL, _help("end", wait="Ethernity 9.8.7")),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
