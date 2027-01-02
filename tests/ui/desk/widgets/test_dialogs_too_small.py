"""Clicks on the message that asks for a larger window."""

from __future__ import annotations

from unittest.mock import patch

from textual.widgets import Label

from ethernity.app.desk.widgets import dialogs
from tests.support.desk import open_dialog
from tests.support.samples import USUAL_WINDOW


async def test_clicks_on_the_message_leave_the_desk_open_while_the_window_changes() -> None:
    async with open_dialog(lambda: dialogs.ErrorDetail("The disk is full.")) as opened:
        await opened.desk.resize(80, 24)
        place = opened.place_of("Make the window larger")
        clicks = 0

        def click_when_removed(label: Label) -> None:
            nonlocal clicks
            if isinstance(label.screen, dialogs.TooSmall):
                opened.click_place(place)
                clicks += 1

        # Each resize replaces the lines. Send the clicks while those lines are leaving.
        with patch.object(Label, "on_unmount", click_when_removed, create=True):
            for width in (81, 80, 81):
                before = clicks
                await opened.desk.resize(width, 24)
                assert clicks > before
        await opened.desk.resize(*USUAL_WINDOW)
        await opened.wait_to_see("The disk is full.")
