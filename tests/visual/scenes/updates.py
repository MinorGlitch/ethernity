"""Pictures of the question about new versions, and of the panels when one is out."""

from __future__ import annotations

import json
from unittest import mock

from ethernity.app.desk import app as desk_app
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.update_check import UpdateCheck
from ethernity.app.desk.update_ways import UpdateWay
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import open_desk, quick_clock
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.snapshots import Scene, Take
from tests.visual.setup import home_with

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


def _start(*keys: str, sees: str, looks: bool = True, way: UpdateWay = _BREW) -> Take:
    """The first screen after a start, when 1.3.0 is out and 1.2.0 is on this computer."""

    async def take(scene: Scene) -> list[str]:
        installed = mock.patch.object(desk_app.Installed, "way_to", lambda _self, _version: way)
        with home_with({}) as records, installed:
            settings = records.parent / "config.toml"
            text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
            if looks:
                text = text.replace("\ncheck = false", "\ncheck = true")
            settings.write_text(text, encoding="utf-8")
            check = UpdateCheck(records.parent / "updates.json", installed="1.2.0", ask=_github)
            app = DeskApp(settings_file=settings, clock=quick_clock(), updates=check)
            async with open_desk(app, size=scene.size) as opened:
                first = "A new version is out" if looks else sees
                await opened.until(lambda: opened.sees(first), first)
                await opened.press(*keys)
                await opened.until(lambda: opened.sees(sees), sees)
                return await scene.capture(opened)

    return take


SCENES = [
    Scene("update-question", _start(sees="Look for new versions", looks=False)),
    Scene(
        "update",
        _start(sees="brew upgrade ethernity"),
        (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW),
    ),
    Scene("update-deb", _start(sees="Open the download", way=_DEB)),
    Scene("update-download", _start(sees="Open the download", way=_DOWNLOAD)),
    Scene("update-news", _start("w", sees="What's new in"), (USUAL_WINDOW, SMALLEST_WINDOW)),
]
