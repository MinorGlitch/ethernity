"""Quitting in the desktop app: the launcher in the tray owns every window, so it ends them all."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from tooling.release.browser_smoke import expect_screen

from ethernity.app import browser
from ethernity.app.desk import app as desk_app
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import desk
from tests.support.waiting import PATIENCE

QUESTION = "Quit and lose this?"


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Stand in for the launcher, which only a real browser window has."""
    asked: list[object] = []

    def ask(app: object) -> bool:
        asked.append(app)
        return True

    monkeypatch.setattr(desk_app, "request_desktop_quit", ask)
    return asked


@pytest.mark.portability
def test_q_in_one_window_ends_the_desktop_app_and_every_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    async def run() -> None:
        server = browser.LocalServer(
            0,
            on_status=lambda _status: None,
            command=[sys.executable, "-m", "ethernity"],
        )
        async with TestClient(
            TestServer(await server._make_app()), cookie_jar=aiohttp.CookieJar(unsafe=True)
        ) as client:
            server.port = client.server.port
            server.public_url = str(client.make_url("/")).rstrip("/")
            await client.get(f"/?token={server.token}")
            async with (
                client.ws_connect("/ws?width=120&height=36", origin=server.public_url) as first,
                client.ws_connect("/ws?width=120&height=36", origin=server.public_url) as second,
            ):
                await expect_screen(first, "New backup")
                await expect_screen(second, "New backup")
                assert not server.quit_requested.is_set()
                await second.send_json(["stdin", "q"])
                await asyncio.wait_for(server.quit_requested.wait(), PATIENCE)
                assert len(server.services) == 2
                await asyncio.wait_for(server.shutdown_desktop(), PATIENCE)
            assert not server.services

    asyncio.run(run())


@pytest.mark.parametrize("key", ["q", "ctrl+c", "ctrl+q"])
def test_the_desk_leaves_closing_to_the_launcher(requests: list[object], key: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.until(lambda: opened.sees("q quit"), "how to quit")
            await opened.press(key)
            await opened.until(lambda: requests == [opened.app], "the request to the launcher")
            assert not opened.closed

    asyncio.run(run())


def test_it_still_asks_first_when_something_would_be_lost(requests: list[object]) -> None:
    tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
    tasks.backup.input_paths = [Path("/records/will.pdf")]

    async def run() -> None:
        async with desk(tasks=tasks) as opened:
            await opened.press("q")
            await opened.until(lambda: opened.sees(QUESTION), "the question")
            await opened.press("escape")
            await opened.until(lambda: not opened.sees(QUESTION), "the question to go")
            assert requests == []

            await opened.press("q")
            await opened.until(lambda: opened.sees(QUESTION), "the question")
            assert requests == []
            await opened.press("right", "enter")
            await opened.until(lambda: requests == [opened.app], "the request to the launcher")
            assert not opened.closed

    asyncio.run(run())


def test_while_files_are_written_the_launcher_is_not_asked(requests: list[object]) -> None:
    async def run() -> None:
        async with desk() as opened:
            assert opened.app.begin_run() is not None
            await opened.press("q")
            await opened.until(lambda: opened.sees("Files are being written"), "the reason")
            assert requests == []

    asyncio.run(run())
