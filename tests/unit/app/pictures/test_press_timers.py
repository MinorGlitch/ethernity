"""The pictures of a run look at the clock only while they are seen and have something to do."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest
from textual.containers import Container

from ethernity.app.desk.pictures.press import (
    KeyTestPicture,
    PageGrid,
    PdfPlaces,
    Press,
    TestFacts as Facts,
)
from tests.support.cells import LONG, ONE_READ, OPENED, HeldClock, OpenStand, key_test, pile, stand

pytestmark = pytest.mark.slow


class _Timer:
    """Let the picture control the timer, but deliver its callbacks by hand."""

    def start(self, _interval: float, callback: Callable[[], None], *, pause: bool) -> _Timer:
        self.running = not pause
        self.callback = callback
        return self

    def resume(self) -> None:
        self.running = True

    def pause(self) -> None:
        self.running = False

    def step(self) -> None:
        assert self.running
        self.callback()


@asynccontextmanager
async def _on_screen(picture: PageGrid | KeyTestPicture | Press) -> AsyncIterator[OpenStand]:
    async with stand(Container(picture)) as opened:
        opened.desk.app.animation_level = "full"
        yield opened


@asynccontextmanager
async def _manual_timer(
    picture: PageGrid | KeyTestPicture | Press,
) -> AsyncIterator[tuple[_Timer, OpenStand]]:
    timer = _Timer()
    with patch.object(picture, "set_interval", timer.start):
        async with _on_screen(picture) as opened:
            yield timer, opened


async def test_the_timer_of_the_pages_runs_only_while_one_turns_white() -> None:
    clock = HeldClock()
    grid = PageGrid(clock)
    async with _manual_timer(grid) as (timer, opened):
        assert not timer.running
        grid.pdfs = _pdfs(0)
        assert not timer.running
        grid.pdfs = _pdfs(4)
        assert timer.running
        clock.now += LONG
        # One last refresh of the finished page, then the timer stops.
        timer.step()
        timer.step()
        assert not timer.running
        grid.pdfs = _pdfs(5)
        assert timer.running
        grid.display = False
        await opened.pilot.pause()
        assert not timer.running
        grid.display = True
        await opened.pilot.pause()
        assert timer.running


def _pdfs(checked: int) -> tuple[PdfPlaces, ...]:
    return (PdfPlaces(pile("backup", 9), 9, checked),)


async def test_the_timer_of_the_test_rests_when_nobody_sees_it_and_at_its_end() -> None:
    clock = HeldClock()
    picture = KeyTestPicture(clock)
    async with _manual_timer(picture) as (timer, opened):
        assert not timer.running
        picture.facts = ONE_READ
        clock.now += LONG
        # The light runs along the line that the test is at.
        timer.step()
        assert timer.running
        picture.display = False
        await opened.pilot.pause()
        assert not timer.running
        picture.display = True
        await opened.pilot.pause()
        assert timer.running
        picture.facts = key_test(1, failed=True)
        timer.step()
        assert not timer.running
        picture.facts = OPENED
        assert timer.running
        clock.now += LONG
        timer.step()
        timer.step()
        assert not timer.running


async def test_the_timer_of_the_press_runs_only_while_there_is_a_moment_to_wait_for() -> None:
    clock = HeldClock()
    press = Press(clock)
    async with _manual_timer(press) as (timer, opened):
        press.pdfs = _pdfs(9)
        assert not timer.running
        # The pages stay for a moment.
        press.test, press.testing = key_test(0), True
        assert timer.running
        clock.now += LONG
        timer.step()
        assert not timer.running
        assert press.has_class("-testing")
        # The opened backup stays until it was read.
        press.test = OPENED
        assert timer.running
        press.display = False
        await opened.pilot.pause()
        assert not timer.running
        press.display = True
        await opened.pilot.pause()
        assert timer.running
        clock.now += LONG
        timer.step()
        assert not timer.running
        press.test, press.testing = Facts(), False
        assert not timer.running
        assert not press.has_class("-testing")


async def test_the_real_timer_changes_from_the_pages_to_the_test() -> None:
    clock = HeldClock()
    press = Press(clock)
    async with _on_screen(press) as opened:
        press.pdfs = _pdfs(9)
        press.test, press.testing = key_test(0), True
        await opened.pilot.pause()
        assert not press.has_class("-testing")
        clock.now += LONG
        await opened.desk.until(lambda: press.has_class("-testing"), "the test of the key")
