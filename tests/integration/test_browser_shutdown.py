"""Leaving browser mode never stops a write halfway through."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from tooling.release.browser_smoke import expect_screen

from ethernity.app import browser

pytestmark = pytest.mark.portability

SUPPORT = Path(__file__).parents[1] / "support"
STOP_TIMEOUT = 0.2


@contextlib.asynccontextmanager
async def browser_mode() -> AsyncIterator[
    tuple[browser.LocalServer, web.AppRunner, aiohttp.ClientSession]
]:
    """Serve plain ``--web`` as run_browser does, without its process-wide signal handling."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((browser.HOST, 0))
        server = browser.LocalServer(listener.getsockname()[1])
        runner = web.AppRunner(
            await server._make_app(), access_log=None, shutdown_timeout=STOP_TIMEOUT
        )
        await runner.setup()
        await web.SockSite(runner, listener).start()
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
                await client.get(server.browser_url)
                yield server, runner, client
        finally:
            await runner.cleanup()


@pytest.fixture
def write_app(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(browser, "STOP_TIMEOUT", STOP_TIMEOUT)
    (tmp_path / "input.txt").write_text("test input")
    (tmp_path / "out").mkdir()
    command = [sys.executable, str(SUPPORT / "desk_terminal_write_app.py"), str(tmp_path), "saving"]
    monkeypatch.setattr(browser, "app_command", lambda: command)


async def wait_for_file(path: Path) -> None:
    async with asyncio.timeout(15):
        while not path.exists():
            await asyncio.sleep(0.02)


@pytest.mark.usefixtures("write_app")
@pytest.mark.parametrize("ending", ["close-tab", "stop-server"])
def test_leaving_browser_mode_finishes_the_write_first(tmp_path, ending) -> None:
    saved = tmp_path / "out" / "backup-test" / "sheet.pdf"

    async def check() -> None:
        async with browser_mode() as (server, runner, client):
            ws = await client.ws_connect(f"{server.public_url}/ws", origin=server.public_url)
            ending_task = None
            try:
                await wait_for_file(tmp_path / "started")
                (service,) = server.services
                process = service._process
                assert process is not None
                if ending == "close-tab":
                    await ws.close()
                    ending_task = asyncio.create_task(service.closed.wait())
                else:
                    ending_task = asyncio.create_task(runner.cleanup())
                # Stay well past every timeout that would terminate the app.
                await asyncio.wait({ending_task}, timeout=STOP_TIMEOUT * 10)
                assert not ending_task.done()
                assert process.returncode is None
                assert not saved.exists()
                (tmp_path / "release").touch()
                await asyncio.wait_for(ending_task, 10)
                assert process.returncode == 0
                assert saved.read_text() == "recovery sheet"
                assert not server.services
            finally:
                (tmp_path / "release").touch()
                await ws.close()
                if ending_task is not None:
                    await asyncio.gather(ending_task, return_exceptions=True)

    asyncio.run(check())


def test_quit_key_closes_only_its_own_browser_session(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    async def check() -> None:
        async with browser_mode() as (server, _runner, client):
            url = f"{server.public_url}/ws"
            async with (
                client.ws_connect(url, origin=server.public_url) as first,
                client.ws_connect(url, origin=server.public_url) as second,
            ):
                await expect_screen(first, "Turn files into pages")
                await expect_screen(second, "Turn files into pages")
                services = set(server.services)
                await first.send_json(["stdin", "q"])
                async with asyncio.timeout(10):
                    while len(server.services) == 2:
                        await asyncio.sleep(0.02)
                assert server.services < services
                assert not second.closed
                assert not server.quit_requested.is_set()

    asyncio.run(check())
