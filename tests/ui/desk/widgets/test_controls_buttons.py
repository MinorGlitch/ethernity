"""Button activation and focus on the tabs in the header."""

from __future__ import annotations

from textual.widgets import Button, Input, Tab

from ethernity.app.desk.widgets.controls import DocTabs, LoudButton
from tests.support.cells import stand


async def test_the_loud_button_shows_its_words_and_key_letter_by_letter() -> None:
    button = LoudButton("Save to [tax] [/]", shortcut="r")
    async with stand(button) as opened:
        assert opened.desk.sees("Save to [tax] [/]  r")
        button.words, button.shortcut = "Choose files", ""
        await opened.pilot.pause()
        assert opened.desk.sees("Choose files")
        assert not opened.desk.sees("Save to")


async def test_enter_and_a_click_press_the_loud_button() -> None:
    button = LoudButton("Review pages", shortcut="r")
    async with stand(button) as opened:
        assert opened.desk.sees("enter continue")
        await opened.press("enter")
        assert len(opened.screen.heard(Button.Pressed)) == 1
    button = LoudButton("Review pages", shortcut="r")
    async with stand(button) as opened:
        await opened.click(button, (5, 1))
        (pressed,) = opened.screen.heard(Button.Pressed)
        assert pressed.button is button


async def test_a_disabled_loud_button_cannot_be_pressed() -> None:
    button = LoudButton("Review pages", disabled=True)
    async with stand(button, Input()) as opened:
        await opened.click(button, (5, 1))
        await opened.press("enter")
        assert opened.screen.heard(Button.Pressed) == []
        assert not button.has_focus


async def test_tabs_are_clicked_and_never_take_the_focus() -> None:
    tabs = DocTabs(Tab("Backup"), Tab("Restore"), Tab("Settings", disabled=True))
    field = Input()
    async with stand(tabs, field) as opened:
        assert field.has_focus
        _, restore, settings = tabs.query(Tab)
        await opened.click(restore, (1, 0))
        assert tabs.active_tab is restore
        await opened.click(settings, (1, 0))
        assert tabs.active_tab is restore
        await opened.press("tab")
        assert field.has_focus
