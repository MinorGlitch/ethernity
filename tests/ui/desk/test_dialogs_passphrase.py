"""The dialog for a passphrase: typed twice, hidden, and told to nobody but the one who asked."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest
from textual import events
from textual.worker import Worker

from ethernity.app.desk.dialogs import PassphraseDialog
from tests.support.desk_dialogs import OpenDialog, open_dialog

SECRET = "plum orbit candle"


def with_dialog(check: Callable[[OpenDialog], Awaitable[None]], *, twice: bool = True) -> None:
    async def run() -> None:
        def make() -> PassphraseDialog:
            return PassphraseDialog("Your own passphrase", "Nobody can reset it.", twice=twice)

        async with open_dialog(make) as opened:
            await opened.wait_to_see("Your own passphrase", "Nobody can reset it.")
            await check(opened)

    asyncio.run(run())


def test_it_is_typed_twice_and_returned() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        assert not opened.sees("plum")
        await opened.press("enter")
        assert opened.answers == []
        await opened.type(SECRET)
        assert not opened.sees("plum")
        await opened.press("enter")
        assert await opened.answer() == SECRET

    with_dialog(check)


def test_one_that_opens_something_is_typed_once() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        await opened.press("enter")
        assert await opened.answer() == SECRET

    with_dialog(check, twice=False)


def test_two_that_differ_are_not_taken() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        await opened.press("enter")
        await opened.type("plum orbit cradle")
        await opened.press("enter")
        await opened.wait_to_see("The two are not the same.")
        assert opened.answers == []
        await opened.press("backspace")
        await opened.wait_until_gone("The two are not the same.")

    with_dialog(check)


def test_an_empty_one_is_not_taken() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.press("enter")
        await opened.wait_to_see("Type a passphrase first.")
        assert opened.answers == []

    with_dialog(check)


def test_one_that_a_backup_takes_is_taken_here_too() -> None:
    """The dialog has no rule of its own: what a passphrase may be is said in one place."""

    async def check(opened: OpenDialog) -> None:
        await opened.type("  ")
        await opened.press("enter")
        assert await opened.answer() == "  "

    with_dialog(check, twice=False)


def test_the_message_stands_below_the_fields_and_the_keys_below_that() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        await opened.press("enter", "x", "enter")
        await opened.wait_to_see("The two are not the same.")
        lines = opened.desk.text.splitlines()
        fields = [y for y, line in enumerate(lines) if "•" in line]
        (message,) = [y for y, line in enumerate(lines) if "The two are not" in line]
        (keys,) = [y for y, line in enumerate(lines) if "esc close" in " ".join(line.split())]
        assert len(fields) == 2
        assert fields[-1] < message < keys

    with_dialog(check)


def test_escape_gives_nothing() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        await opened.press("escape")
        assert await opened.answer() is None

    with_dialog(check)


def test_it_can_be_shown_and_hidden_again() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        assert "ctrl+r show what you typed" in opened.keys
        await opened.press("ctrl+r")
        await opened.wait_to_see(SECRET)
        assert "ctrl+r hide it" in opened.keys
        await opened.press("ctrl+r")
        await opened.wait_until_gone(SECRET)

    with_dialog(check)


def test_no_message_worker_log_or_repr_has_it(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def check(opened: OpenDialog) -> None:
        dialog = opened.host.screen
        await opened.type(SECRET)
        await opened.press("enter")
        await opened.type(SECRET)
        told = [repr(node) for node in dialog.walk_children(with_self=True)]
        workers: list[Worker[object]] = list(opened.host.workers)
        told += [f"{worker!r} {worker.description}" for worker in workers]
        await opened.press("enter")
        assert await opened.answer() == SECRET
        # A field also tells what is in it when it loses the focus, as when the dialog closes.
        await opened.wait_until_gone("Your own passphrase")
        assert opened.host.overheard == []
        assert SECRET not in "\n".join([*told, repr(dialog), caplog.text])

    with_dialog(check)


def test_a_hidden_one_can_not_be_copied() -> None:
    async def check(opened: OpenDialog) -> None:
        await opened.type(SECRET)
        await opened.press("shift+home", "ctrl+x", "ctrl+c")
        # Nothing is copied from a hidden field, so ctrl+c is the key to quit there: it asks.
        await opened.wait_to_see("Quit and lose this?", "a passphrase")
        assert opened.host.clipboard == ""
        await opened.press("escape")
        await opened.wait_until_gone("Quit and lose this?")
        await opened.press("end", "enter")
        await opened.type(SECRET)
        await opened.press("enter")
        assert await opened.answer() == SECRET

    with_dialog(check)


@pytest.mark.parametrize(
    ("pasted", "words"),
    [("plum\norbit", "more than one line"), ("plum\x1b[31m", "can't be typed")],
)
def test_a_paste_that_would_lose_something_is_refused(pasted: str, words: str) -> None:
    async def check(opened: OpenDialog) -> None:
        opened.host.post_message(events.Paste(pasted))
        await opened.wait_to_see(words)
        await opened.press("enter")
        await opened.wait_to_see("Type a passphrase first.")

    with_dialog(check)


def test_a_pasted_line_with_its_line_break_is_taken() -> None:
    async def check(opened: OpenDialog) -> None:
        opened.host.post_message(events.Paste(f"{SECRET}\n"))
        await opened.wait_to_see("•••")
        await opened.press("enter")
        assert await opened.answer() == SECRET

    with_dialog(check, twice=False)
