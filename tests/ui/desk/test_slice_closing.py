"""Closing the terminal or the browser during a write waits until nothing half-written is left."""

from __future__ import annotations

import asyncio
import contextlib
import re
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import psutil
import pytest

from tests.support.desk_backup import on_the_desk

# On Windows this skips these tests as well: its consoles send no such signals.
from tests.support.terminal_session import (
    TerminalSession,
    check_exit,
    end_session,
    terminal_session,
    wait_until,
)

pytestmark = pytest.mark.portability

APP, SERVER = "desk_terminal_write_app.py", "desk_browser_write_server.py"
SAVED = ["backup-test", "backup-test/sheet.pdf"]


def saved(folder: Path) -> list[str]:
    out = folder / "out"
    return sorted(path.relative_to(out).as_posix() for path in out.rglob("*"))


@pytest.mark.parametrize("ending", ["window-closed", "SIGTERM"])
def test_closing_the_terminal_cancels_the_write_and_removes_its_files(
    tmp_path: Path, ending: str
) -> None:
    with terminal_session(tmp_path, APP, "rendering") as session:
        wait_until((tmp_path / "started").exists)
        assert saved(tmp_path) != []
        end_session(session, ending)
        check_exit(session, ending)
    assert saved(tmp_path) == []


@pytest.mark.parametrize("ending", ["window-closed", "SIGTERM"])
def test_closing_the_terminal_while_it_saves_finishes_that_first(
    tmp_path: Path, ending: str
) -> None:
    with terminal_session(tmp_path, APP, "saving") as session:
        wait_until((tmp_path / "started").exists)
        end_session(session, ending)
        with pytest.raises(subprocess.TimeoutExpired):
            session.process.wait(1)
        (tmp_path / "release").touch()
        check_exit(session, ending)
    assert saved(tmp_path) == SAVED


@contextlib.asynccontextmanager
async def open_tab(
    folder: Path, phase: str
) -> AsyncIterator[tuple[TerminalSession, aiohttp.ClientWebSocketResponse]]:
    """Browser mode in a terminal, with one tab in the middle of a write."""
    with terminal_session(folder, SERVER, phase) as session:
        link = re.compile(rb"(http://127\.0\.0\.1:\d+)/\?token=\S+\s")
        await asyncio.to_thread(wait_until, lambda: link.search(session.output))
        found = link.search(session.output)
        assert found is not None
        origin = found[1].decode()
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            await client.get(found[0].decode().strip())
            async with client.ws_connect(f"{origin}/ws?width=120&height=36", origin=origin) as tab:
                await asyncio.to_thread(wait_until, (folder / "started").exists)
                yield session, tab


@on_the_desk
async def test_closing_the_browser_tab_finishes_the_write_first(tmp_path: Path) -> None:
    async with open_tab(tmp_path, "saving") as (session, tab):
        desks = psutil.Process(session.process.pid).children(recursive=True)
        assert desks
        await tab.close()
        _, still_there = await asyncio.to_thread(psutil.wait_procs, desks, 1)
        assert set(still_there) == set(desks)
        (tmp_path / "release").touch()
        _, still_there = await asyncio.to_thread(psutil.wait_procs, desks, 30)
        assert not still_there
        assert saved(tmp_path) == SAVED


@on_the_desk
async def test_ctrl_c_in_the_terminal_of_the_browser_mode_cancels_the_write(
    tmp_path: Path,
) -> None:
    async with open_tab(tmp_path, "rendering") as (session, _tab):
        await asyncio.to_thread(end_session, session, "ctrl+c")
        await asyncio.to_thread(check_exit, session, "ctrl+c")
        assert saved(tmp_path) == []
