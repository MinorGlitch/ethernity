"""Words from elsewhere in a dialog: the text of an error, and names in a question."""

from __future__ import annotations

import asyncio

from ethernity.app.desk.widgets.dialogs import Confirm, ErrorDetail, QuitDialog
from tests.support.desk import open_dialog
from tests.support.samples import SMALLEST_WINDOW

ERROR = "Traceback [bold]\n  File 'a[/].py'\n\x1b[31mOSError: disk full"


def test_the_text_of_an_error_is_shown_as_it_is_and_can_be_copied() -> None:
    async def run() -> None:
        async with open_dialog(lambda: ErrorDetail(ERROR)) as opened:
            await opened.wait_to_see("Traceback [bold]", "  File 'a[/].py'", "[31mOSError: disk")
            await opened.wait_to_see("esc close")
            assert "\x1b" not in opened.desk.text
            assert opened.keys == "c copy esc close"
            await opened.press("c")
            await opened.wait_to_see("Sent to the clipboard.")
            assert opened.host.clipboard == ERROR.replace("\x1b", "\ufffd")
            await opened.press("escape")
            assert await opened.answer() is None

    asyncio.run(run())


def test_a_long_error_scrolls_and_the_keys_stay_in_view() -> None:
    async def run() -> None:
        lines = "\n".join(f"line {number}." for number in range(200))
        async with open_dialog(lambda: ErrorDetail(lines), size=SMALLEST_WINDOW) as opened:
            await opened.wait_to_see("line 0.", "esc close")
            await opened.press("end")
            await opened.wait_to_see("line 199.", "esc close")

    asyncio.run(run())


def test_a_question_shows_names_letter_by_letter() -> None:
    async def run() -> None:
        def make() -> Confirm:
            return Confirm(
                "Replace a\x1bb[red]?",
                "It is in c\x1bd.\nIt can't be undone.",
                yes="Replace e\x1b[red]",
                no="Keep f\x1b[red]",
            )

        async with open_dialog(make) as opened:
            await opened.wait_to_see("Replace a\ufffdb[red]?", "It is in c\ufffdd.", "undone")
            assert opened.sees("Replace e\ufffd[red]", "Keep f\ufffd[red]")
            assert "\x1b" not in opened.desk.text
            await opened.press("enter")
            assert await opened.answer() is False

    asyncio.run(run())


def test_quitting_shows_names_letter_by_letter() -> None:
    async def run() -> None:
        async with open_dialog(lambda: QuitDialog([("a\x1b[red]", "b\x1b[red]")])) as opened:
            await opened.wait_to_see("a\ufffd[red]", "b\ufffd[red]")
            assert "\x1b" not in opened.desk.text

    asyncio.run(run())
