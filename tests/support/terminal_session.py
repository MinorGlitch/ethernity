"""Run a desk or browser server as its own process group on POSIX."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from io import FileIO
from pathlib import Path

import aiohttp
import pytest

from tests.support.commands import home_environment

if sys.platform == "win32":
    pytest.skip("Windows consoles do not send these signals", allow_module_level=True)

import fcntl
import pty
import termios

SUPPORT = Path(__file__).parent
# What moves the cursor, colours the text or asks the terminal something.
_CONTROLS = re.compile(
    rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\^_=>]"
)
_WORD = re.compile(r"[^\W\d_]{2}")
_LINK = re.compile(rb"(http://127\.0\.0\.1:\d+)/\?token=\S+\s")


async def wait_until(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(30):
        while not condition():
            await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def write_process(
    directory: Path, script: str, phase: str, **streams
) -> AsyncIterator[asyncio.subprocess.Process]:
    (directory / "input.txt").write_text("test input")
    (directory / "out").mkdir()
    env = {
        **os.environ,
        **home_environment(directory / "home"),
        "TERM": "xterm-256color",
        "XDG_CONFIG_HOME": str(directory / "config"),
        "PYTHONPATH": os.pathsep.join(
            filter(None, (os.environ.get("PYTHONPATH"), str(SUPPORT.parents[1])))
        ),
    }
    # The app must read its own terminal size and choose its own driver.
    for name in ("COLUMNS", "LINES", "TEXTUAL_DRIVER"):
        env.pop(name, None)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(SUPPORT / "apps" / script),
        str(directory),
        phase,
        env=env,
        start_new_session=True,
        **streams,
    )
    try:
        yield process
    finally:
        # A normal shutdown already waited for the child. Only a still-running server
        # or a failed test needs its process group terminated.
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()


@contextlib.asynccontextmanager
async def browser_tab(
    directory: Path, output: bytes | bytearray
) -> AsyncIterator[aiohttp.ClientWebSocketResponse]:
    """Open the server's printed link and wait until the tab has staged a write."""
    await wait_until(lambda: _LINK.search(output))
    match = _LINK.search(output)
    assert match is not None
    origin = match[1].decode()
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
        response = await client.get(match[0].decode().strip())
        response.raise_for_status()
        async with client.ws_connect(f"{origin}/ws", origin=origin, autoping=False) as tab:
            try:
                await wait_until((directory / "started").exists)
                yield tab
            finally:
                (directory / "release").touch()


@dataclass
class TerminalSession:
    process: asyncio.subprocess.Process
    master: FileIO
    directory: Path
    output: bytearray = field(default_factory=bytearray)

    def read_output(self) -> None:
        # Drain the terminal on the event loop so closing the window cannot race a reader thread.
        try:
            data = self.master.read(65536)
        except OSError:
            data = b""  # Linux reports EIO when the slave closes.
        if data:
            self.output.extend(data)
        elif data == b"":
            asyncio.get_running_loop().remove_reader(self.master)

    def shown(self) -> str:
        """Show the last words rather than pages of drawings on failure."""
        text = _CONTROLS.sub(b"\n", self.output).decode("utf-8", "replace")
        words = [piece.strip() for piece in text.split("\n") if _WORD.search(piece)]
        return "\n".join(words[-60:])

    def close_window(self) -> None:
        if not self.master.closed:
            asyncio.get_running_loop().remove_reader(self.master)
            self.master.close()

    async def end(self, ending: str) -> None:
        if ending == "window-closed":
            self.close_window()
        elif ending == "ctrl+c":
            # The terminal interrupts every process of the command.
            self.master.write(b"\x03")
        elif ending == "SIGHUP-twice":
            self.process.send_signal(signal.SIGHUP)
            # Two at once can arrive as one. Wait for the first to be heard.
            await wait_until((self.directory / "ending").exists)
            self.process.send_signal(signal.SIGHUP)
        else:
            self.process.send_signal(getattr(signal, ending))

    async def check_exit(self, ending: str) -> None:
        code = await asyncio.wait_for(self.process.wait(), 30)
        if ending == "window-closed":
            # Python reports 120 when it cannot flush output to the closed terminal.
            assert code in (0, 120)
        elif ending == "SIGHUP-twice":
            # The repeat may arrive while Python itself is exiting.
            assert code in (0, -signal.SIGHUP)
        else:
            assert code == 0


@contextlib.asynccontextmanager
async def terminal_session(
    directory: Path, script: str, phase: str, *, nohup: bool = False
) -> AsyncIterator[TerminalSession]:
    def take_terminal() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)

    parent_fd, child_fd = pty.openpty()
    with FileIO(parent_fd, "r+") as master, FileIO(child_fd, "r+") as slave:
        os.set_blocking(parent_fd, False)
        termios.tcsetwinsize(parent_fd, (40, 120))
        async with write_process(
            directory,
            script,
            phase,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            preexec_fn=take_terminal,
        ) as process:
            slave.close()
            session = TerminalSession(process, master, directory)
            asyncio.get_running_loop().add_reader(master, session.read_output)
            try:
                yield session
            except (AssertionError, TimeoutError) as failed:
                seen = directory / "terminal"
                failed.add_note(
                    f"App terminal: {seen.read_text() if seen.exists() else 'unknown'}. "
                    f"It showed last:\n{session.shown()}"
                )
                raise
            finally:
                session.close_window()
