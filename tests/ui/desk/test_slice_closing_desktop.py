"""Closing a window of the desktop app, or quitting it, waits for the write of that window."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from ethernity.app import browser
from ethernity.app.desktop_session import DesktopStatus
from tests.support.desk_backup import on_the_desk

pytestmark = pytest.mark.portability

APP = Path(__file__).parents[2] / "support" / "apps" / "desk_terminal_write_app.py"


@pytest.mark.parametrize("way", ["close the window", "quit"])
@on_the_desk
async def test_a_write_is_finished_before_the_window_is_gone(tmp_path: Path, way: str) -> None:
    (tmp_path / "input.txt").write_text("test input", encoding="utf-8")
    (tmp_path / "out").mkdir()
    busy = asyncio.Event()

    def note(status: DesktopStatus) -> None:
        if status.busy:
            busy.set()

    server = browser.LocalServer(
        0, on_status=note, command=[sys.executable, str(APP), str(tmp_path), "saving"]
    )
    async with TestClient(
        TestServer(await server._make_app()), cookie_jar=aiohttp.CookieJar(unsafe=True)
    ) as client:
        server.port = client.server.port
        server.public_url = str(client.make_url("/")).rstrip("/")
        await client.get(f"/?token={server.token}")
        window = await client.ws_connect("/ws?width=120&height=36", origin=server.public_url)
        try:
            await asyncio.wait_for(busy.wait(), 30)
            (service,) = server.services
            if way == "quit":
                closing = asyncio.create_task(server.shutdown_desktop())
            else:
                await window.close()
                closing = asyncio.create_task(service.closed.wait())
            _, waiting = await asyncio.wait({closing}, timeout=1)
            assert waiting
            assert not (tmp_path / "out" / "backup-test").exists()
            (tmp_path / "release").touch()
            await asyncio.wait_for(closing, 30)
            assert (tmp_path / "out" / "backup-test" / "sheet.pdf").exists()
            assert not server.services
        finally:
            (tmp_path / "release").touch()
            await window.close()
