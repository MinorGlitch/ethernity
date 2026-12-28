"""Run a desk in a terminal of its own, and end that terminal the way a system does.

Windows consoles send no such signals. A module that imports this one is skipped there.
"""

from __future__ import annotations

import contextlib
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.support.commands import home_environment

if sys.platform == "win32":
    pytest.skip("Windows consoles do not send these signals", allow_module_level=True)

import fcntl
import pty
import struct
import termios

SUPPORT = Path(__file__).parent
_LOOKS_AGAIN_AFTER = 0.02
# What moves the cursor, colours the text or asks the terminal something.
_CONTROLS = re.compile(
    rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\^_=>]"
)
_WORD = re.compile(r"[^\W\d_]{2}")
_LAST_LINES = 60
_SIZE = struct.Struct("HHHH")
_LINES, _COLUMNS = 40, 120


@dataclass
class TerminalSession:
    """An app that owns a terminal, as it does in a terminal window."""

    process: subprocess.Popen[bytes]
    master: int
    # The folder of the test. The app makes files in it that say how far it is.
    directory: Path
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

    def shown(self) -> str:
        """The last words that the app wrote, one piece to a line, for a failure to tell."""
        text = _CONTROLS.sub(b"\n", bytes(self.output)).decode("utf-8", "replace")
        # Drawings come in many pieces without a word, and would push the words out.
        words = [piece.strip() for piece in text.split("\n") if _WORD.search(piece)]
        return "\n".join(words[-_LAST_LINES:])

    def size(self) -> str:
        """The size that the terminal has, for a failure to tell."""
        try:
            lines, columns, *_ = _SIZE.unpack(
                fcntl.ioctl(self.master, termios.TIOCGWINSZ, bytes(_SIZE.size))
            )
        except OSError as error:
            return f"unknown ({error})"
        return f"{columns} x {lines}"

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
    # The app has to read the size of its terminal, not one that the environment left.
    left_over = {name: environment.pop(name, None) for name in ("COLUMNS", "LINES")}
    environment.pop("TEXTUAL_DRIVER", None)
    master, slave = pty.openpty()
    # A terminal says its size on its own end.
    fcntl.ioctl(master, termios.TIOCSWINSZ, _SIZE.pack(_LINES, _COLUMNS, 0, 0))

    def take_terminal() -> None:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)

    process = subprocess.Popen(
        [sys.executable, str(SUPPORT / "apps" / script), str(directory), *args],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=environment,
        start_new_session=True,
        preexec_fn=take_terminal,
    )
    os.close(slave)
    session = TerminalSession(process, master, directory)
    try:
        yield session
    except AssertionError as failed:
        # A wait that ran out says nothing about where the app stood.
        seen = directory / "terminal"
        failed.add_note(
            f"The terminal was {session.size()}, the environment had {left_over}. "
            f"The app: {seen.read_text(encoding='utf-8') if seen.exists() else 'said nothing'}. "
            f"It showed last:\n{session.shown()}"
        )
        raise
    finally:
        # Browser sessions share the server's process group. Reap them after a failure too.
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        session.close_window()


def wait_until(condition: Callable[[], object], timeout: float = 30) -> None:
    deadline, never = time.monotonic() + timeout, threading.Event()
    while not condition():
        assert time.monotonic() < deadline, "The app did not reach the expected state"
        never.wait(_LOOKS_AGAIN_AFTER)


def end_session(session: TerminalSession, ending: str) -> None:
    """End it by "window-closed", "ctrl+c", "SIGHUP-twice" or the name of a signal."""
    if ending == "window-closed":
        session.close_window()
    elif ending == "ctrl+c":
        # The terminal interrupts every process of the command, not only the server.
        os.write(session.master, b"\x03")
    elif ending == "SIGHUP-twice":
        # The shell and the terminal can both report that the window closed.
        session.process.send_signal(signal.SIGHUP)
        # Two at once would arrive as one, so the second waits until the first was heard.
        wait_until((session.directory / "ending").exists)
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
