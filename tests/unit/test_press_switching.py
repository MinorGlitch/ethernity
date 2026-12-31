"""When the test of the key takes the place of the pages, and when that is over."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
from textual import on

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.pictures.press import (
    KeyTestPicture,
    PageGrid,
    PdfPlaces,
    Press,
    TestFacts as Facts,
)
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskModels
from tests.support.cells import KEY_BACK, LONG, OPENED, Stand, key_test, passphrase_test, pile
from tests.support.desk import open_desk
from tests.support.runs import HeldClock

pytestmark = pytest.mark.slow


class _PressStand(Stand):
    """It counts how often the press says that the opened backup was read."""

    through = 0

    @on(Press.Through)
    def count_it(self) -> None:
        self.through += 1


class _OpenPress:
    def __init__(
        self,
        press: Press,
        clock: HeldClock,
        screen: _PressStand,
        pause: Callable[[], Awaitable[None]],
    ) -> None:
        self.press, self.clock, self.screen, self.settle = press, clock, screen, pause

    async def go_on(self, seconds: float = 0.0) -> None:
        """Let the time pass in steps, as a run does."""

        await self.settle()
        for _step in range(round(seconds / 0.1)):
            self.clock.now += 0.1
            self.press.step_on()
        await self.settle()

    @property
    def shown(self) -> str:
        names = {
            "pages": self.press.query_one(PageGrid).display,
            "test": self.press.query_one(KeyTestPicture).display,
        }
        return " and ".join(name for name, is_shown in names.items() if is_shown)


@asynccontextmanager
async def _press(*, animations: bool = True) -> AsyncIterator[_OpenPress]:
    clock = HeldClock()
    press = Press(clock)
    app = DeskApp(TaskModels.fresh(SettingsTaskState()))
    async with open_desk(app) as desk:
        if not animations:
            app.animation_level = "none"
        screen = _PressStand(press)
        await desk.show(screen)
        opened = _OpenPress(press, clock, screen, desk.settle)
        await opened.go_on()
        yield opened


def _pdfs(checked: int) -> tuple[PdfPlaces, ...]:
    return (PdfPlaces(pile("backup", 9), 9, checked),)


def test_the_test_comes_when_all_pages_were_white_for_a_moment() -> None:
    async def run() -> None:
        async with _press() as opened:
            opened.press.pdfs = _pdfs(4)
            await opened.go_on(LONG)
            assert opened.shown == "pages"
            opened.press.pdfs = _pdfs(9)
            opened.press.test, opened.press.testing = key_test(0), True
            await opened.go_on()
            assert opened.shown == "pages"
            await opened.go_on(0.3)
            assert opened.shown == "pages"
            await opened.go_on(1)
            assert opened.shown == "test"
            # The next run begins with its pages.
            opened.press.pdfs = _pdfs(0)
            opened.press.test, opened.press.testing = Facts(), False
            await opened.go_on()
            assert opened.shown == "pages"

    asyncio.run(run())


def test_pages_that_were_white_long_ago_stay_for_a_moment_too() -> None:
    async def run() -> None:
        async with _press() as opened:
            opened.press.pdfs = _pdfs(9)
            await opened.go_on(LONG)
            opened.press.test, opened.press.testing = key_test(0), True
            await opened.go_on(0.3)
            assert opened.shown == "pages"
            await opened.go_on(1)
            assert opened.shown == "test"

    asyncio.run(run())


@pytest.mark.parametrize(("animations", "checked"), [(True, None), (False, 9), (False, 4)])
def test_the_test_is_there_at_once(animations: bool, checked: int | None) -> None:
    async def run() -> None:
        async with _press(animations=animations) as opened:
            if checked is not None:
                opened.press.pdfs = _pdfs(checked)
            await opened.go_on()
            assert opened.shown == "pages"
            opened.press.test, opened.press.testing = key_test(0), True
            await opened.go_on()
            assert opened.shown == "test"

    asyncio.run(run())


@pytest.mark.parametrize("animations", [True, False])
def test_the_screen_is_told_once_in_each_run_that_the_backup_was_read(animations: bool) -> None:
    async def run() -> None:
        async with _press(animations=animations) as opened:
            press, screen = opened.press, opened.screen
            for runs in (1, 2):
                press.test, press.testing = KEY_BACK, True
                await opened.go_on(LONG)
                assert screen.through == runs - 1
                press.test = OPENED
                await opened.go_on(2)
                assert screen.through == runs - 1
                await opened.go_on(4)
                assert screen.through == runs
                await opened.go_on(LONG)
                assert screen.through == runs
                press.test, press.testing = Facts(), False
                await opened.go_on(LONG)
                assert screen.through == runs

    asyncio.run(run())


@pytest.mark.parametrize(
    "facts",
    [key_test(1, failed=True), key_test(2, key=True, failed=True), passphrase_test(failed=True)],
    ids=["sheet", "backup", "without shards"],
)
def test_a_failed_test_stays_and_the_screen_is_never_told(facts: Facts) -> None:
    async def run() -> None:
        async with _press() as opened:
            opened.press.pdfs = _pdfs(9)
            opened.press.test, opened.press.testing = facts, True
            await opened.go_on(3 * LONG)
            assert opened.shown == "test"
            assert opened.screen.through == 0

    asyncio.run(run())


def test_an_open_backup_says_nothing_before_the_run_is_at_the_test() -> None:
    async def run() -> None:
        async with _press() as opened:
            opened.press.test = OPENED
            await opened.go_on(LONG)
            assert opened.shown == "pages"
            assert opened.screen.through == 0

    asyncio.run(run())
