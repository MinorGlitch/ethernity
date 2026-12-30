"""Clicks on the message that asks for a larger window."""

from __future__ import annotations

import asyncio

from textual import events
from textual.message import Message

from ethernity.app.desk.widgets.dialogs import ErrorDetail
from tests.support.desk import OpenDialog, open_dialog
from tests.support.samples import USUAL_WINDOW


def test_clicks_on_the_message_leave_the_desk_open_while_the_window_changes() -> None:
    async def run() -> None:
        covered: list[tuple[OpenDialog, tuple[int, int]]] = []
        clicks = 0

        def click_as_a_line_goes(message: Message) -> None:
            nonlocal clicks
            if isinstance(message, events.Unmount):
                for opened, place in covered:
                    opened.click_place(place)
                    clicks += 1

        async with open_dialog(
            lambda: ErrorDetail("The disk is full."), watch=click_as_a_line_goes
        ) as opened:
            await opened.desk.resize(80, 24)
            # Each change of the window writes the message anew.
            covered.append((opened, opened.place_of("Make the window larger")))
            for width in (81, 80, 81):
                before = clicks
                await opened.desk.resize(width, 24)
                await opened.wait_to_see(f"{width} x 24 now")
                assert clicks > before
            covered.clear()
            await opened.desk.resize(*USUAL_WINDOW)
            await opened.wait_to_see("The disk is full.")

    asyncio.run(run())
