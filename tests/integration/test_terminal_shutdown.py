"""Ending a terminal session never leaves a half-written backup behind."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import psutil
import pytest

from tests.support.terminal_session import (
    TerminalSession,
    browser_tab,
    terminal_session,
    wait_until,
)

TERMINAL_ENDINGS = pytest.mark.parametrize(
    "ending",
    [
        "SIGHUP",
        "SIGHUP-twice",
        pytest.param("SIGTERM", marks=pytest.mark.portability),
        pytest.param("window-closed", marks=pytest.mark.portability),
    ],
)


async def check_waits(session: TerminalSession, ending: str, told: str) -> None:
    """The app must still be waiting for its write after acknowledging the signal."""
    await wait_until((session.directory / told).exists)
    # The marker acknowledges only the first hangup. Allow time for the second.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(session.process.wait(), 1 if ending == "SIGHUP-twice" else 0.2)


def assert_saved(directory: Path) -> None:
    out = directory / "out"
    assert sorted(path.relative_to(out).as_posix() for path in out.rglob("*")) == [
        "backup-test",
        "backup-test/sheet.pdf",
    ]
    assert (out / "backup-test" / "sheet.pdf").read_text() == "shard"


@TERMINAL_ENDINGS
async def test_ending_the_session_cancels_the_write_and_removes_its_files(tmp_path, ending) -> None:
    async with terminal_session(tmp_path, "desk_terminal_write_app.py", "rendering") as session:
        await wait_until((tmp_path / "started").exists)
        assert list((tmp_path / "out").iterdir())
        await session.end(ending)
        await session.check_exit(ending)
    assert not list((tmp_path / "out").iterdir())


@TERMINAL_ENDINGS
async def test_ending_the_session_during_the_final_save_finishes_it(tmp_path, ending) -> None:
    async with terminal_session(tmp_path, "desk_terminal_write_app.py", "saving") as session:
        await wait_until((tmp_path / "started").exists)
        await session.end(ending)
        await check_waits(session, ending, "told-by-signal")
        (tmp_path / "release").touch()
        await session.check_exit(ending)
    assert_saved(tmp_path)


@pytest.mark.parametrize("ending", ["SIGHUP", "SIGHUP-twice", "SIGTERM", "window-closed"])
async def test_ending_an_idle_session_closes_the_app(tmp_path, ending) -> None:
    async with terminal_session(tmp_path, "desk_terminal_write_app.py", "idle") as session:
        await wait_until((tmp_path / "started").exists)
        await session.end(ending)
        await session.check_exit(ending)


@contextlib.asynccontextmanager
async def browser_session(
    directory: Path, phase: str, *, nohup: bool = False
) -> AsyncIterator[tuple[TerminalSession, aiohttp.ClientWebSocketResponse]]:
    async with (
        terminal_session(directory, "desk_browser_write_server.py", phase, nohup=nohup) as session,
        browser_tab(directory, session.output) as tab,
    ):
        yield session, tab


@pytest.mark.parametrize("ending", ["SIGHUP", "SIGHUP-twice", "SIGTERM", "ctrl+c", "window-closed"])
async def test_ending_browser_mode_from_its_terminal_finishes_the_save(tmp_path, ending) -> None:
    async with browser_session(tmp_path, "saving") as (session, _tab):
        await session.end(ending)
        await check_waits(session, ending, "told-by-server")
        (tmp_path / "release").touch()
        await session.check_exit(ending)
    assert_saved(tmp_path)


@pytest.mark.portability
async def test_closing_the_browser_tab_finishes_the_write_first(tmp_path) -> None:
    async with browser_session(tmp_path, "saving") as (session, tab):
        desks = psutil.Process(session.process.pid).children(recursive=True)
        assert desks
        await tab.close()
        _, alive = await asyncio.to_thread(psutil.wait_procs, desks, 1)
        assert set(alive) == set(desks)
        (tmp_path / "release").touch()
        _, alive = await asyncio.to_thread(psutil.wait_procs, desks, 30)
        assert not alive
        assert_saved(tmp_path)


@pytest.mark.portability
async def test_ctrl_c_in_browser_mode_cancels_a_write_that_is_not_yet_saving(tmp_path) -> None:
    async with browser_session(tmp_path, "rendering") as (session, _tab):
        assert list((tmp_path / "out").iterdir())
        await session.end("ctrl+c")
        await session.check_exit("ctrl+c")
    assert not list((tmp_path / "out").iterdir())


async def test_stopping_browser_mode_twice_does_not_wait_for_the_save(tmp_path) -> None:
    async with browser_session(tmp_path, "saving") as (session, _tab):
        sessions = psutil.Process(session.process.pid).children(recursive=True)
        assert sessions
        await session.end("SIGTERM")
        await check_waits(session, "SIGTERM", "told-by-server")
        await session.end("SIGTERM")
        await asyncio.wait_for(session.process.wait(), 30)
        _, alive = await asyncio.to_thread(psutil.wait_procs, sessions, 10)
        assert not alive
        assert not (tmp_path / "write-timed-out").exists()


async def test_nohup_keeps_browser_mode_running_after_its_terminal_closes(tmp_path) -> None:
    async with browser_session(tmp_path, "saving", nohup=True) as (session, tab):
        await session.end("SIGHUP")
        session.close_window()
        (tmp_path / "release").touch()
        # The PDF is visible before publication releases its lock. With nohup there
        # is no process exit to wait for, so wait for the final directory listing.
        out = tmp_path / "out"
        await wait_until(lambda: list(out.iterdir()) == [out / "backup-test"])
        assert_saved(tmp_path)
        # A stuck server could outlive the terminal too. The same tab must still answer.
        async with asyncio.timeout(10):
            await tab.ping(b"after hangup")
            async for message in tab:
                if message.type == aiohttp.WSMsgType.PONG:
                    assert message.data == b"after hangup"
                    break
            else:
                pytest.fail("The browser session closed after a hangup")
        assert not (tmp_path / "ending").exists()
        assert session.process.returncode is None
