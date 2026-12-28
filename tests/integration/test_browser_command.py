"""The browser server can serve another app than the installed command."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from tooling.release.browser_smoke import expect_screen

from ethernity.app import browser
from ethernity.app.desktop_session import DesktopStatus

pytestmark = pytest.mark.portability

SHELL_APP = Path(__file__).parents[1] / "support" / "apps" / "shell_app.py"


def test_server_starts_the_given_command_and_reports_its_activity(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    async def check() -> None:
        statuses: list[DesktopStatus] = []
        server = browser.LocalServer(
            0, on_status=statuses.append, command=[sys.executable, str(SHELL_APP)]
        )
        async with TestClient(
            TestServer(await server._make_app()), cookie_jar=aiohttp.CookieJar(unsafe=True)
        ) as client:
            server.port = client.server.port
            server.public_url = str(client.make_url("/")).rstrip("/")
            await client.get(f"/?token={server.token}")
            async with client.ws_connect("/ws", origin=server.public_url) as tab:
                await expect_screen(tab, "The app that was asked for")
                async with asyncio.timeout(10):
                    while DesktopStatus("Running", True) not in statuses:
                        await asyncio.sleep(0.02)
            async with asyncio.timeout(10):
                while server.services:
                    await asyncio.sleep(0.02)
            assert statuses[-1] == DesktopStatus("Ready", False)

    asyncio.run(check())
