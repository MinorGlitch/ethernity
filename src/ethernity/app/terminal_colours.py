"""Ask the terminal for its colours, before Textual takes over its input."""

from __future__ import annotations

import os
import re
import select
import signal
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from time import monotonic

from textual import constants

from ethernity.app.desk.palettes import Palette, from_colours

if sys.platform != "win32":
    import termios
    import tty

# How long to wait, in seconds: for a sign that the terminal answers at all, for its background and
# then for the other colours, and for the end of what a slow line still brings. The second one only
# passes in full when a terminal keeps a colour to itself, and the third one only begins when the
# end is not there by then.
FIRST_WAIT = 0.3
COLOURS_WAIT = 1.0
END_WAIT = 4.0

# Where the cursor is. Every terminal tells that, and Textual drops the answer when it is late,
# while it would take a late colour for keys. So the colours are only asked for after this one,
# and it is asked once more after them: most terminals answer in order. A program between the app
# and the terminal, such as tmux, may tell where the cursor is by itself and pass the colours on.
# So the background is asked for alone: when it does not come, no other colour can come late.
_CURSOR = b"\x1b[6n"
_CURSOR_ANSWER = re.compile(rb"\x1b\[\d+;\d+R")
_NAMES = {
    b"10": "foreground",
    b"11": "background",
    **{b"4;%d" % number: f"color{number}" for number in range(1, 7)},
}
_GROUND = b"11"
_PART = rb"([0-9a-fA-F]{1,4})"
_COLOUR = re.compile(
    rb"\x1b\](1[01]|4;[1-6]);rgba?:"
    + b"/".join([_PART] * 3)
    + rb"(?:/[0-9a-fA-F]{1,4})?(?:\x07|\x1b\\)"
)


def ask_terminal() -> Palette | None:
    """The colours of the terminal that this app is about to start in.

    None when it doesn't tell them all, and when there is no terminal, as in the browser.
    """

    if constants.DRIVER is not None:
        return None
    # Textual reads the first one and draws on the last one, so these two are the terminal.
    source, output, target = sys.__stdin__, sys.__stdout__, sys.__stderr__
    if not (source and output and target):
        return None
    if any(stream.closed or not stream.isatty() for stream in (source, output, target)):
        return None
    return ask_colours(source.fileno(), target.fileno())


def ask_colours(source: int, target: int) -> Palette | None:
    """Ask the terminal behind two file descriptors, and leave it as it was.

    None on Windows, where a terminal is not asked this way.
    """

    # Under an if, not after a return: the type check for Windows leaves out a branch, but
    # reads on after a return.
    if sys.platform != "win32":
        try:
            with _reading_keys(source):
                os.write(target, _CURSOR)
                if not _CURSOR_ANSWER.search(_read(source, FIRST_WAIT, _CURSOR_ANSWER.search)):
                    return None
                found = _ask_for(source, target, [_GROUND])
                if found:
                    found |= _ask_for(source, target, [code for code in _NAMES if code != _GROUND])
        except (OSError, termios.error):
            return None
        # A look of half its colours would be neither that of the terminal nor the usual one.
        return from_colours(found) if len(found) == len(_NAMES) else None

    return None


def _ask_for(source: int, target: int, codes: Sequence[bytes]) -> dict[str, str]:
    """The colours with these codes, as far as the terminal tells them.

    The answer about the cursor is read too, or the next question would take it for its own.
    """

    def has_all(answer: bytes) -> bool:
        return len(_colours(answer)) >= len(codes)

    os.write(target, b"".join(b"\x1b]%s;?\x1b\\" % code for code in codes) + _CURSOR)
    answer = _read(source, COLOURS_WAIT, has_all)
    return _colours(_read(source, END_WAIT, _CURSOR_ANSWER.search, answer))


if sys.platform != "win32":

    @contextmanager
    def _reading_keys(source: int) -> Iterator[None]:
        """Get what arrives at once and unseen.

        A signal that ends the app waits until this is over.
        """

        before = termios.tcgetattr(source)
        blocked = signal.pthread_sigmask(
            signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP}
        )
        try:
            # At once: the other ways first wait until the terminal has taken all that was written.
            tty.setcbreak(source, termios.TCSANOW)
            yield
        finally:
            try:
                # Drop what came too late to be read.
                termios.tcflush(source, termios.TCIFLUSH)
                termios.tcsetattr(source, termios.TCSANOW, before)
            finally:
                # Also when the terminal has gone meanwhile, and the lines above raise.
                signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def _read(
    source: int, wait: float, is_all: Callable[[bytes], object], answer: bytes = b""
) -> bytes:
    end = monotonic() + wait
    while not is_all(answer) and (left := end - monotonic()) > 0:
        if select.select([source], [], [], left)[0]:
            told = os.read(source, 4096)
            if not told:
                break
            answer += told
    return answer


def _colours(answer: bytes) -> dict[str, str]:
    return {
        _NAMES[code]: "#" + "".join(f"{_byte(part):02x}" for part in parts)
        for code, *parts in _COLOUR.findall(answer)
    }


def _byte(part: bytes) -> int:
    return round(int(part, 16) * 255 / (16 ** len(part) - 1))


__all__ = [
    "COLOURS_WAIT",
    "END_WAIT",
    "FIRST_WAIT",
    "ask_colours",
    "ask_terminal",
]
