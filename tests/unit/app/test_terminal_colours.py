"""The colours of the terminal: what it answers, when it is asked, and how it is left."""

import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from io import StringIO
from threading import Thread, get_ident
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest
from textual import constants

from ethernity.app import terminal_colours
from ethernity.app.terminal_colours import ask_colours, ask_terminal

if sys.platform == "win32":
    pytest.skip("Windows is never asked", allow_module_level=True)

import pty
import select
import termios
import tty

_PENDIN = getattr(termios, "PENDIN", 0)
HERE = b"\x1b[6n"
AT = b"\x1b[5;1R"
GROUND = b"\x1b]11;rgb:1e1e/1e1e/2e2e\x1b\\"
# In all the lengths that a part of a colour may have.
OTHERS = (
    b"\x1b]10;rgb:cdcd/d6d6/f4f4\x07"
    b"\x1b]4;1;rgb:ff/00/00\x07\x1b]4;2;rgb:000/fff/000\x07\x1b]4;3;rgb:f/f/0\x07"
    b"\x1b]4;4;rgba:0000/0000/ffff/ffff\x07\x1b]4;5;rgb:ffff/0/ffff\x07\x1b]4;6;rgb:0/f/f\x1b\\"
)
FIRST, SECOND = b"]11;?", b"]4;6;?"


@contextmanager
def _terminal(*answers: tuple[bytes, bytes]) -> Iterator[tuple[int, Callable[[], bytes]]]:
    """A terminal that answers when it has got a question, and all that it was asked."""

    ours, theirs = pty.openpty()
    questions = [b""]
    end = monotonic() + 5

    def listen(wait: float) -> bool:
        there = bool(select.select([ours], [], [], wait)[0])
        if there:
            questions[0] += os.read(ours, 4096)
        return there

    def answer() -> None:
        for question, reply in answers:
            while question not in questions[0] and monotonic() < end:
                listen(0.05)
            os.write(ours, reply)

    def asked() -> bytes:
        thread.join()
        while listen(0):
            pass
        return questions[0]

    thread = Thread(target=answer)
    thread.start()
    try:
        yield theirs, asked
    finally:
        thread.join()
        os.close(ours)
        os.close(theirs)


def _state(terminal: int) -> list[object]:
    state = termios.tcgetattr(terminal)
    # The system may note in here that it has yet to look for the end of a line.
    state[3] &= ~_PENDIN
    return state


def test_a_terminal_tells_its_colours() -> None:
    with _terminal((HERE, AT), (FIRST, GROUND + AT), (SECOND, OTHERS + AT)) as (terminal, _):
        before = _state(terminal)
        found = ask_colours(terminal, terminal)

        assert _state(terminal) == before

    assert found is not None
    assert (found.background, found.foreground) == ("#1e1e2e", "#cdd6f4")
    assert (found.red, found.green, found.orange) == ("#ff0000", "#00ff00", "#ffff00")
    assert (found.blue, found.magenta, found.cyan) == ("#0000ff", "#ff00ff", "#00ffff")


def test_answers_can_come_in_pieces_and_between_keys() -> None:
    ground, others = b"ab" + GROUND + b"\x1b[A" + AT, OTHERS.replace(b"\x07", b"\x07c") + AT
    pieces = [(FIRST, ground[at : at + 7]) for at in range(0, len(ground), 7)]
    pieces += [(SECOND, others[at : at + 7]) for at in range(0, len(others), 7)]

    with _terminal((HERE, b"x\x1b[5;"), (HERE, b"12R"), *pieces) as (terminal, _):
        assert ask_colours(terminal, terminal) is not None


def test_a_silent_terminal_is_not_asked_for_colours(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terminal_colours, "FIRST_WAIT", 0.05)

    with _terminal((HERE, b"")) as (terminal, asked):
        before, blocked = _state(terminal), signal.pthread_sigmask(signal.SIG_BLOCK, ())
        assert ask_colours(terminal, terminal) is None

        assert _state(terminal) == before
        assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == blocked
        assert asked() == HERE


def test_a_slow_line_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terminal_colours, "COLOURS_WAIT", 0)
    late = [(FIRST, GROUND + AT), (SECOND, OTHERS + AT)]

    with _terminal((HERE, AT), *late) as (terminal, _):
        assert ask_colours(terminal, terminal) is not None


def test_an_early_word_about_the_cursor_does_not_end_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # As tmux does: it tells where the cursor is by itself, and the terminal tells its colours.
    told = [AT, AT, GROUND, AT, OTHERS]
    ours, terminal = pty.openpty()
    look = select.select

    def one_at_a_time(*ends: Any) -> tuple[list[int], list[int], list[int]]:
        os.write(ours, told.pop(0))
        return look(*ends)

    try:
        with monkeypatch.context() as slow:
            slow.setattr(terminal_colours.select, "select", one_at_a_time)
            assert ask_colours(terminal, terminal) is not None
        assert not told
    finally:
        os.close(ours)
        os.close(terminal)


def test_without_a_background_no_other_colour_is_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terminal_colours, "COLOURS_WAIT", 0.1)

    with _terminal((HERE, AT), (FIRST, AT)) as (terminal, asked):
        assert ask_colours(terminal, terminal) is None
        assert asked() == HERE + b"\x1b]11;?\x1b\\" + HERE


def test_some_of_the_colours_are_not_enough(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    monkeypatch.setattr(terminal_colours, "COLOURS_WAIT", 0.1)

    for name, told in (
        ("nothing", b""),
        ("the first cut", OTHERS[24:]),
        ("the last not ended", OTHERS[:-1]),
        ("no numbers", b"\x1b]10;rgb:x/y/z\x07"),
    ):
        answers = (HERE, AT), (FIRST, GROUND + AT), (SECOND, told + AT)
        with subtests.test(name), _terminal(*answers) as (terminal, _):
            before = _state(terminal)
            assert ask_colours(terminal, terminal) is None
            assert _state(terminal) == before


def test_what_comes_too_late_is_not_taken_for_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(terminal_colours, "FIRST_WAIT", 0.05)
    ours, terminal = pty.openpty()
    late = [GROUND]

    def too_late(*_: object) -> tuple[list[int], list[int], list[int]]:
        while late:
            os.write(ours, late.pop())
        return [], [], []

    try:
        # So that a key can be read at once, and not at the end of a line.
        tty.setcbreak(terminal)
        with monkeypatch.context() as slow:
            slow.setattr(terminal_colours.select, "select", too_late)
            assert ask_colours(terminal, terminal) is None

        assert select.select([terminal], [], [], 0)[0] == []
    finally:
        os.close(ours)
        os.close(terminal)


def test_the_app_is_only_ended_when_the_terminal_is_as_it_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(terminal_colours, "FIRST_WAIT", 0.05)
    found: list[list[object]] = []
    ours, terminal = pty.openpty()

    def end_the_app(*_: object) -> tuple[list[int], list[int], list[int]]:
        signal.pthread_kill(get_ident(), signal.SIGTERM)
        return [], [], []

    before = signal.signal(signal.SIGTERM, lambda *_: found.append(_state(terminal)))
    try:
        as_it_was = _state(terminal)
        with monkeypatch.context() as slow:
            slow.setattr(terminal_colours.select, "select", end_the_app)
            assert ask_colours(terminal, terminal) is None

        assert found == [as_it_was]
    finally:
        signal.signal(signal.SIGTERM, before)
        os.close(ours)
        os.close(terminal)


def test_ctrl_c_leaves_the_terminal_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    with _terminal() as (terminal, _):
        before = _state(terminal)
        monkeypatch.setattr(terminal_colours.select, "select", interrupt)
        with pytest.raises(KeyboardInterrupt):
            ask_colours(terminal, terminal)
        monkeypatch.undo()

        assert _state(terminal) == before


def test_a_terminal_that_goes_away_leaves_no_signal_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def gone(*_: object) -> None:
        raise termios.error(5, "Input/output error")

    with _terminal() as (terminal, _):
        before = signal.pthread_sigmask(signal.SIG_BLOCK, ())
        monkeypatch.setattr(terminal_colours, "FIRST_WAIT", 0.05)
        monkeypatch.setattr(terminal_colours.termios, "tcflush", gone)
        try:
            assert ask_colours(terminal, terminal) is None
            assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == before
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
            monkeypatch.undo()


def test_what_is_no_terminal_tells_nothing() -> None:
    source, target = os.pipe()
    try:
        assert ask_colours(source, target) is None
    finally:
        os.close(source)
        os.close(target)


class _Screen(StringIO):
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return -1


def test_only_a_real_terminal_is_asked(
    monkeypatch: pytest.MonkeyPatch, subtests: pytest.Subtests
) -> None:
    for other in ("__stdin__", "__stdout__", "__stderr__", "driver", None):
        with subtests.test(other=other), monkeypatch.context() as patch:
            asked = Mock(return_value=None)
            patch.setattr(terminal_colours, "ask_colours", asked)
            patch.setattr(constants, "DRIVER", "some:Driver" if other == "driver" else None)
            for stream in ("__stdin__", "__stdout__", "__stderr__"):
                patch.setattr(sys, stream, StringIO() if stream == other else _Screen())

            ask_terminal()
            assert asked.call_count == (other is None)

            patch.setattr(sys, "__stdin__", None)
            assert ask_terminal() is None


def test_windows_loads_this_and_is_never_asked() -> None:
    code = (
        "import sys; sys.modules['termios'] = sys.modules['tty'] = None\n"
        "import ethernity.app.desk.palettes, textual.app\n"
        "sys.platform = 'win32'\n"
        "from ethernity.app import terminal_colours\n"
        "assert terminal_colours.ask_terminal() is None\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
