"""Ending a terminal session never leaves a half-written backup behind."""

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

from tests.support.desk_closing import (
    TerminalSession,
    check_exit,
    end_session,
    terminal_session,
    wait_until,
)

TERMINAL_ENDINGS = pytest.mark.parametrize(
    "ending", ["SIGHUP", "SIGHUP-twice", "SIGTERM", "window-closed"]
)


def check_waits(session: TerminalSession, ending: str, told: str) -> None:
    """The process stays for its write after it heard the ending, which the file ``told`` says."""
    wait_until((session.directory / told).exists)
    # The file says nothing about a second hangup, so that one gets more time to do harm.
    with pytest.raises(subprocess.TimeoutExpired):
        session.process.wait(1 if ending == "SIGHUP-twice" else 0.2)


@TERMINAL_ENDINGS
def test_ending_the_session_cancels_the_write_and_removes_its_files(tmp_path, ending) -> None:
    with terminal_session(tmp_path, "desk_terminal_write_app.py", "rendering") as session:
        wait_until((tmp_path / "started").exists)
        assert list((tmp_path / "out").iterdir()) != []
        end_session(session, ending)
        check_exit(session, ending)
    assert list((tmp_path / "out").iterdir()) == []


@TERMINAL_ENDINGS
def test_ending_the_session_during_the_final_save_finishes_it(tmp_path, ending) -> None:
    with terminal_session(tmp_path, "desk_terminal_write_app.py", "saving") as session:
        wait_until((tmp_path / "started").exists)
        end_session(session, ending)
        check_waits(session, ending, "told-by-signal")
        (tmp_path / "release").touch()
        check_exit(session, ending)
    assert_saved(tmp_path)


@TERMINAL_ENDINGS
def test_ending_an_idle_session_closes_the_app(tmp_path, ending) -> None:
    with terminal_session(tmp_path, "desk_terminal_write_app.py", "idle") as session:
        wait_until((tmp_path / "started").exists)
        end_session(session, ending)
        check_exit(session, ending)


def assert_saved(directory: Path) -> None:
    assert [path.name for path in (directory / "out").iterdir()] == ["backup-test"]
    assert (directory / "out" / "backup-test" / "sheet.pdf").read_text() == "recovery sheet"


@contextlib.asynccontextmanager
async def browser_session(
    directory: Path, phase: str, *, nohup: bool = False
) -> AsyncIterator[TerminalSession]:
    """Run ``--web`` in a terminal, with one browser tab in the middle of a write."""
    with terminal_session(directory, "desk_browser_write_server.py", phase, nohup=nohup) as session:
        link = re.compile(rb"(http://127\.0\.0\.1:\d+)/\?token=\S+\s")
        await asyncio.to_thread(wait_until, lambda: link.search(session.output))
        match = link.search(session.output)
        assert match is not None
        origin = match[1].decode()
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            await client.get(match[0].decode().strip())
            async with client.ws_connect(f"{origin}/ws", origin=origin):
                await asyncio.to_thread(wait_until, (directory / "started").exists)
                try:
                    yield session
                finally:
                    (directory / "release").touch()


@pytest.mark.parametrize("ending", ["SIGHUP", "SIGHUP-twice", "SIGTERM", "ctrl+c", "window-closed"])
def test_ending_browser_mode_from_its_terminal_finishes_the_save(tmp_path, ending) -> None:
    async def check() -> None:
        async with browser_session(tmp_path, "saving") as session:
            await asyncio.to_thread(end_session, session, ending)
            await asyncio.to_thread(check_waits, session, ending, "told-by-server")
            (tmp_path / "release").touch()
            await asyncio.to_thread(check_exit, session, ending)
        # The server exits last, so its sessions are over and their output is complete.
        assert_saved(tmp_path)

    asyncio.run(check())


def test_ctrl_c_in_browser_mode_cancels_a_write_that_is_not_yet_saving(tmp_path) -> None:
    async def check() -> None:
        async with browser_session(tmp_path, "rendering") as session:
            await asyncio.to_thread(end_session, session, "ctrl+c")
            await asyncio.to_thread(check_exit, session, "ctrl+c")
        assert list((tmp_path / "out").iterdir()) == []

    asyncio.run(check())


def test_stopping_browser_mode_twice_does_not_wait_for_the_save(tmp_path) -> None:
    async def check() -> None:
        async with browser_session(tmp_path, "saving") as session:
            sessions = psutil.Process(session.process.pid).children(recursive=True)
            end_session(session, "SIGTERM")
            await asyncio.to_thread(check_waits, session, "SIGTERM", "told-by-server")
            end_session(session, "SIGTERM")
            await asyncio.to_thread(session.process.wait, 30)
            _, alive = await asyncio.to_thread(psutil.wait_procs, sessions, 10)
            assert not alive

    asyncio.run(check())


def test_nohup_keeps_browser_mode_running_after_its_terminal_closes(tmp_path) -> None:
    async def check() -> None:
        async with browser_session(tmp_path, "saving", nohup=True) as session:
            end_session(session, "SIGHUP")
            (tmp_path / "release").touch()
            with pytest.raises(subprocess.TimeoutExpired):
                await asyncio.to_thread(session.process.wait, 3)

    asyncio.run(check())
