"""The pictures of a run look at the clock only while they are seen and have something to do."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
from textual.containers import Container
from textual.widget import Widget

from ethernity.app.desk.pictures.press import (
    KeyTestPicture,
    PageGrid,
    PdfPlaces,
    Press,
    TestFacts as Facts,
)
from tests.support.cells import LONG, ONE_READ, OPENED, OpenStand, key_test, pile, stand
from tests.support.runs import HeldClock
from tests.support.samples import HIGH_WINDOW

pytestmark = pytest.mark.slow


class _Steps:
    """How often each picture was stepped on."""

    def __init__(self) -> None:
        self.of: dict[Widget, int] = {}

    def count(self, widget: Widget) -> None:
        self.of[widget] = self.of.get(widget, 0) + 1


class _Grid(PageGrid):
    steps = _Steps()

    def step_on(self) -> None:
        self.steps.count(self)
        super().step_on()


class _Test(KeyTestPicture):
    steps = _Steps()

    def step_on(self) -> None:
        self.steps.count(self)
        super().step_on()


class _Press(Press):
    steps = _Steps()

    def step_on(self) -> None:
        self.steps.count(self)
        super().step_on()


@asynccontextmanager
async def _beside_a_moving_one(
    picture: _Grid | _Test | _Press,
) -> AsyncIterator[Callable[[], Awaitable[bool]]]:
    """Put it on the screen. The function tells whether its timer runs.

    It waits for a picture that never stops, not for a time.
    """

    metronome = _Test(HeldClock())
    metronome.facts = ONE_READ
    async with stand(Container(metronome), Container(picture), size=HIGH_WINDOW) as opened:

        async def runs() -> bool:
            await _steps(opened, metronome, 2)
            before = picture.steps.of.get(picture, 0)
            await _steps(opened, metronome, 4)
            return picture.steps.of.get(picture, 0) > before

        yield runs


async def _steps(opened: OpenStand, metronome: _Test, count: int) -> None:
    last = metronome.steps.of.get(metronome, 0) + count
    await opened.desk.until(lambda: metronome.steps.of.get(metronome, 0) >= last, "a few moments")


def _pdfs(checked: int) -> tuple[PdfPlaces, ...]:
    return (PdfPlaces(pile("backup", 9), 9, checked),)


def test_the_timer_of_the_pages_runs_only_while_one_turns_white() -> None:
    async def run() -> None:
        clock = HeldClock()
        grid = _Grid(clock)
        async with _beside_a_moving_one(grid) as runs:
            assert not await runs()
            grid.pdfs = _pdfs(0)
            assert not await runs()
            grid.pdfs = _pdfs(4)
            assert await runs()
            clock.now += LONG
            assert not await runs()
            grid.pdfs = _pdfs(5)
            assert await runs()
            # It goes on when it is seen again, and not before.
            grid.display = False
            assert not await runs()
            grid.display = True
            assert await runs()

    asyncio.run(run())


def test_the_timer_of_the_test_rests_when_nobody_sees_it_and_at_its_end() -> None:
    async def run() -> None:
        clock = HeldClock()
        picture = _Test(clock)
        async with _beside_a_moving_one(picture) as runs:
            assert not await runs()
            picture.facts = ONE_READ
            clock.now += LONG
            # The light runs along the line that the test is at.
            assert await runs()
            # A run that was stopped leaves the test like this, and hides it.
            picture.display = False
            assert not await runs()
            picture.display = True
            picture.facts = key_test(1, failed=True)
            assert not await runs()
            picture.facts = OPENED
            assert await runs()
            clock.now += LONG
            assert not await runs()

    asyncio.run(run())


def test_the_timer_of_the_press_runs_only_while_there_is_a_moment_to_wait_for() -> None:
    async def run() -> None:
        clock = HeldClock()
        press = _Press(clock)
        async with _beside_a_moving_one(press) as runs:
            press.pdfs = _pdfs(9)
            assert not await runs()
            # The pages stay for a moment.
            press.test, press.testing = key_test(0), True
            assert await runs()
            clock.now += LONG
            assert not await runs()
            assert press.has_class("-testing")
            # The opened backup stays until it was read.
            press.test = OPENED
            assert await runs()
            press.display = False
            assert not await runs()
            press.display = True
            assert await runs()
            clock.now += LONG
            assert not await runs()
            press.test, press.testing = Facts(), False
            assert not await runs()
            assert not press.has_class("-testing")

    asyncio.run(run())
