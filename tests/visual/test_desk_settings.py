"""Pictures of Settings."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from unittest import mock

import pytest

from ethernity.app.desk.app import DeskApp
from tests.support.desk_pictures import (
    LARGE_WINDOW,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    Picture,
    Size,
    check_picture,
    home_with,
    photograph,
)
from tests.support.desk_settings import BUILT_IN, open_settings


def _settings(
    *, light: str = "Design", then: tuple[str, ...] = (), wait: str = "", **lines: str
) -> Callable[[Size], Awaitable[str]]:
    """Settings with these lines in the file, and this row lit."""

    async def take(size: Size) -> str:
        # A notice stays for the picture.
        notice = mock.patch.object(DeskApp, "NOTIFICATION_TIMEOUT", 600)
        with home_with({}) as records, notice:
            folder = records.parent / ".config" / "ethernity"
            folder.mkdir(parents=True)
            async with open_settings(folder, text=_file(lines), size=size) as settings:
                await settings.light(light)
                await settings.press(*then)
                await settings.wait_to_see(wait)
                return await photograph(settings.desk)

    return take


def _file(lines: Mapping[str, str]) -> str:
    """The built-in settings file, with other values."""
    text = BUILT_IN.splitlines()
    for key, value in lines.items():
        (place,) = (at for at, line in enumerate(text) if line.startswith(f"{key} = "))
        text[place] = f"{key} = {value}"
    return "\n".join(text)


_CHANGED = {"style": '"maritime"', "payload_codec": '"raw"', "show_internals": "true"}

PICTURES = [
    *(
        Picture("settings", size, _settings(style='"maritime"'))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture(
        "settings-density",
        USUAL_WINDOW,
        _settings(light="QR code density", style='"maritime"', chunk_size="1024"),
    ),
    Picture("settings-rare", USUAL_WINDOW, _settings(light="Compression", **_CHANGED)),
    Picture("settings-end", USUAL_WINDOW, _settings(light="Put everything back", **_CHANGED)),
    Picture(
        "settings-number",
        USUAL_WINDOW,
        _settings(light="QR code density", then=("enter", "0", "enter"), wait="not such a"),
    ),
    Picture("settings-wrong", USUAL_WINDOW, _settings(chunk_size='"many"', wait="put the wrong")),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
