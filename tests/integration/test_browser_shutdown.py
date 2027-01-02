"""Leaving browser mode never stops a write halfway through."""

from __future__ import annotations

import asyncio
import socket
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import psutil
import pytest
from aiohttp import web
from tooling.release.browser_smoke import expect_screen

from ethernity.app import browser

pytestmark = pytest.mark.portability

SUPPORT = Path(__file__).parents[1] / "support" / "apps"
STOP_TIMEOUT = 0.2


@pytest.fixture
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


@pytest.mark.parametrize("ending", ["close-tab", "stop-server"])
async def test_leaving_browser_mode_finishes_the_write_first(
    tmp_path, ending, browser_mode, monkeypatch
) -> None:
    server, runner, client = browser_mode
    monkeypatch.setattr(browser, "STOP_TIMEOUT", STOP_TIMEOUT)
    (tmp_path / "input.txt").write_text("test input")
    (tmp_path / "out").mkdir()
    saved = tmp_path / "out" / "backup-test" / "sheet.pdf"
    command = [sys.executable, str(SUPPORT / "desk_terminal_write_app.py"), str(tmp_path), "saving"]
    monkeypatch.setattr(browser, "app_command", lambda: command)

    async with (
        client.ws_connect(f"{server.public_url}/ws", origin=server.public_url) as ws,
        asyncio.TaskGroup() as tasks,
    ):
        try:
            async with asyncio.timeout(15):
                while not (tmp_path / "started").exists():
                    await asyncio.sleep(0.02)
            (service,) = server.services
            process = service._process
            assert process is not None
            root = psutil.Process(process.pid)
            processes = [root, *root.children(recursive=True)]
            if ending == "close-tab":
                await ws.close()
                ending_task = tasks.create_task(service.closed.wait())
            else:
                ending_task = tasks.create_task(runner.cleanup())
            async with asyncio.timeout(10):
                while not (tmp_path / "told-by-server").exists():
                    await asyncio.sleep(0.02)
            # Stay well past every timeout that would terminate the app.
            await asyncio.wait({ending_task}, timeout=STOP_TIMEOUT * 10)
            assert not ending_task.done()
            assert process.returncode is None
            assert all(child.is_running() for child in processes)
            assert not saved.exists()
            (tmp_path / "release").touch()
            await asyncio.wait_for(ending_task, 10)
            assert process.returncode == 0
            _, alive = await asyncio.to_thread(psutil.wait_procs, processes, timeout=5)
            assert not alive
            assert set((tmp_path / "out").rglob("*")) == {saved.parent, saved}
            assert saved.read_text() == "shard"
            assert not server.services
        finally:
            (tmp_path / "release").touch()


async def test_quit_key_closes_only_its_own_browser_session(browser_mode) -> None:
    server, _runner, client = browser_mode
    url = f"{server.public_url}/ws"
    async with (
        client.ws_connect(url, origin=server.public_url) as first,
        client.ws_connect(url, origin=server.public_url) as second,
    ):
        await expect_screen(first, "Turn files into pages")
        await expect_screen(second, "Turn files into pages")
        assert len(server.services) == 2
        await first.send_json(["stdin", "q"])
        async with asyncio.timeout(10):
            while not first.closed:
                await first.receive()
            while len(server.services) == 2:
                await asyncio.sleep(0.02)
        assert len(server.services) == 1
        await second.send_json(["stdin", "\r"])
        await expect_screen(second, "more options")
        assert not server.quit_requested.is_set()
