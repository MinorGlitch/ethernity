"""Ending a terminal session never leaves a half-written backup behind."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import psutil
import pytest

from tests.support.environment import home_environment

if sys.platform == "win32":
    pytest.skip("Windows consoles do not send these signals", allow_module_level=True)

import fcntl
import pty
import struct
import termios

SUPPORT = Path(__file__).parents[1] / "support"


@dataclass
class TerminalSession:
    """An app that owns a terminal, as it does in a terminal window."""

    process: subprocess.Popen[bytes]
    master: int
    output: bytearray = field(default_factory=bytearray)
    closing: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        self.reader = threading.Thread(target=self.read_output, daemon=True)
        self.reader.start()

    def read_output(self) -> None:
        with contextlib.suppress(OSError):
            while not self.closing.is_set():
                if select.select([self.master], [], [], 0.05)[0]:
                    self.output += os.read(self.master, 65536)

    def close_window(self) -> None:
        """Hang up for real: the kernel signals the app and its terminal stops working."""
        if not self.closing.is_set():
            # macOS cannot close a terminal that another thread is reading.
            self.closing.set()
            self.reader.join()
            os.close(self.master)


@contextlib.contextmanager
def terminal_session(
    directory: Path, script: str, *args: str, nohup: bool = False
) -> Iterator[TerminalSession]:
    (directory / "input.txt").write_text("test input")
    (directory / "out").mkdir()
    environment = {
        **os.environ,
        **home_environment(directory / "home"),
        "TERM": "xterm-256color",
        "XDG_CONFIG_HOME": str(directory / "config"),
        "PYTHONPATH": os.pathsep.join(
            filter(None, (os.environ.get("PYTHONPATH"), str(SUPPORT.parents[1])))
        ),
    }
    environment.pop("TEXTUAL_DRIVER", None)
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

    def take_terminal() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)

    process = subprocess.Popen(
        [sys.executable, str(SUPPORT / script), str(directory), *args],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=environment,
        start_new_session=True,
        preexec_fn=take_terminal,
    )
    os.close(slave)
    session = TerminalSession(process, master)
    try:
        yield session
    finally:
        # Browser sessions share the server's process group. Reap them after a failure too.
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        session.close_window()


def wait_until(condition: Callable[[], object], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "The app did not reach the expected state"
        time.sleep(0.02)


def end_session(session: TerminalSession, ending: str) -> None:
    if ending == "window-closed":
        session.close_window()
    elif ending == "ctrl+c":
        # The terminal interrupts every process of the command, not only the server.
        os.write(session.master, b"\x03")
    elif ending == "SIGHUP-twice":
        # The shell and the terminal can both report that the window closed.
        session.process.send_signal(signal.SIGHUP)
        time.sleep(0.2)
        session.process.send_signal(signal.SIGHUP)
    else:
        session.process.send_signal(getattr(signal, ending))


def check_exit(session: TerminalSession, ending: str) -> None:
    returncode = session.process.wait(30)
    if ending == "window-closed":
        # Python reports 120 when it cannot flush output to the closed terminal.
        assert returncode in (0, 120)
    elif ending == "SIGHUP-twice":
        # The repeat may arrive after the app has closed, while Python itself is exiting.
        assert returncode in (0, -signal.SIGHUP)
    else:
        assert returncode == 0


TERMINAL_ENDINGS = pytest.mark.parametrize(
    "ending", ["SIGHUP", "SIGHUP-twice", "SIGTERM", "window-closed"]
)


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
        with pytest.raises(subprocess.TimeoutExpired):
            session.process.wait(1)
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
            with pytest.raises(subprocess.TimeoutExpired):
                await asyncio.to_thread(session.process.wait, 1)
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
            with pytest.raises(subprocess.TimeoutExpired):
                await asyncio.to_thread(session.process.wait, 1)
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
