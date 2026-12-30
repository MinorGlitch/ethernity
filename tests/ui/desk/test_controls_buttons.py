"""The loud button, the tabs of the header and the solid progress bar."""

from __future__ import annotations

import asyncio
from itertools import takewhile

from textual.widgets import Button, Input, Tab, Tabs

from ethernity.app.desk.widgets.controls import DocTabs, LoudButton, PageProgress
from tests.support.cells import stand
from tests.support.samples import USUAL_WINDOW


def test_the_loud_button_shows_its_words_and_key_letter_by_letter() -> None:
    async def run() -> None:
        button = LoudButton("Save to [tax] [/]", shortcut="r")
        async with stand(button) as opened:
            assert opened.desk.sees("Save to [tax] [/]  r")
            button.words, button.shortcut = "Choose files", ""
            await opened.pilot.pause()
            assert opened.desk.sees("Choose files")
            assert not opened.desk.sees("Save to")

    asyncio.run(run())


def test_enter_and_a_click_press_the_loud_button() -> None:
    async def run() -> None:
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

    asyncio.run(run())


def test_a_disabled_loud_button_cannot_be_pressed() -> None:
    async def run() -> None:
        button = LoudButton("Review pages", disabled=True)
        async with stand(button, Input()) as opened:
            await opened.click(button, (5, 1))
            await opened.press("enter")
            assert opened.screen.heard(Button.Pressed) == []
            assert not button.has_focus

    asyncio.run(run())


def test_tabs_are_clicked_and_never_take_the_focus() -> None:
    async def run() -> None:
        tabs = DocTabs(Tab("Backup"), Tab("Restore"), Tab("Settings", disabled=True))
        field = Input()
        async with stand(tabs, field) as opened:
            assert field.has_focus
            _, restore, settings = tabs.query(Tab)
            await opened.click(restore, (1, 0))
            assert tabs.active_tab is restore
            assert opened.screen.heard(Tabs.TabActivated)[-1].tab is restore
            await opened.click(settings, (1, 0))
            assert tabs.active_tab is restore
            await opened.press("tab")
            assert field.has_focus

    asyncio.run(run())


def test_the_progress_bar_is_solid_in_every_state() -> None:
    async def run() -> None:
        bar = PageProgress(total=6)
        async with stand(bar, size=USUAL_WINDOW) as opened:
            for done in (0, 3, 6):
                bar.progress = done
                await opened.pilot.pause()
                assert opened.desk.text.splitlines()[0] == "█" * 120
            bar.total = None
            await opened.pilot.pause()
            assert opened.desk.text.splitlines()[0] == "█" * 120

    asyncio.run(run())


def _filled(bar: PageProgress) -> int:
    """How many cells at the start of a bar have the colour of its first one."""
    first, *others = bar.query_one("#bar").render_line(0)
    same = takewhile(lambda part: part.style == first.style, others)
    return first.cell_length + sum(part.cell_length for part in same)


def test_a_bar_fills_the_same_cells_whenever_it_was_told_how_far() -> None:
    """The stock bar counts in half cells, but only when it knew its width as it was told."""

    async def run() -> None:
        early, late = PageProgress(total=360), PageProgress(total=360)
        early.progress = 100
        async with stand(early, late, size=USUAL_WINDOW) as opened:
            late.progress = 100
            await opened.desk.until(lambda: 0 < _filled(late) < 120, "the later bar")
            assert _filled(early) == _filled(late) == 33

    asyncio.run(run())
