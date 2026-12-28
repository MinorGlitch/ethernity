"""Pictures of the question about new versions, and of the panels when one is out."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from unittest import mock

import pytest

from ethernity.app.desk import app as desk_app
from ethernity.app.desk.app import DeskApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.update_check import UpdateCheck
from ethernity.tasks.update_ways import UpdateWay
from tests.support.desk import open_desk, quick_clock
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

_NOTES = """## Highlights
- **Add files**: Add to a backup without reprinting it
- **Rebuild**: Fold updates into one fresh backup
- **Browser**: The same app, opened with --web
- **Preview**: See and count the pages before printing
- **Recovery kit**: Scan its pages in any order
- **Linux**: Packages for Debian, Ubuntu and Fedora
"""
_BREW = UpdateWay("brew upgrade ethernity", needs_download=False)
_DEB = UpdateWay("sudo apt install ./ethernity-v1.3.0-linux-x64.deb", needs_download=True)
_DOWNLOAD = UpdateWay(None, needs_download=True)


def _github() -> bytes:
    return json.dumps({"tag_name": "v1.3.0", "body": _NOTES}).encode()


def _start(
    *keys: str, sees: str, looks: bool = True, way: UpdateWay = _BREW
) -> Callable[[Size], Awaitable[str]]:
    """The first screen after a start, when 1.3.0 is out and 1.2.0 is on this computer."""

    async def take(size: Size) -> str:
        installed = mock.patch.object(desk_app.Installed, "way_to", lambda _self, _version: way)
        with home_with({}) as records, installed:
            settings = records.parent / "config.toml"
            text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
            if looks:
                text = text.replace("\ncheck = false", "\ncheck = true")
            settings.write_text(text, encoding="utf-8")
            check = UpdateCheck(records.parent / "updates.json", installed="1.2.0", ask=_github)
            app = DeskApp(settings_file=settings, clock=quick_clock(), updates=check)
            async with open_desk(app, size=size) as opened:
                first = "A new version is out" if looks else sees
                await opened.until(lambda: opened.sees(first), first)
                await opened.press(*keys)
                await opened.until(lambda: opened.sees(sees), sees)
                return await photograph(opened)

    return take


PICTURES = [
    Picture("update-question", USUAL_WINDOW, _start(sees="Look for new versions", looks=False)),
    *(
        Picture("update", size, _start(sees="brew upgrade ethernity"))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("update-deb", USUAL_WINDOW, _start(sees="Open the download", way=_DEB)),
    Picture("update-download", USUAL_WINDOW, _start(sees="Open the download", way=_DOWNLOAD)),
    *(
        Picture("update-news", size, _start("w", sees="What's new in"))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
