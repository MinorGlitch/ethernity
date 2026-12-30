"""Below 116 x 34 the desk only asks for a larger window, and nothing is lost."""

from __future__ import annotations

import asyncio
from threading import Event
from typing import Any

import pytest
from textual import work
from textual.app import ComposeResult
from textual.widgets import Input, Static

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.widgets.dialogs import DeskDialog, DeskScreen, TooSmall
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import Desk, desk, open_desk
from tests.support.waiting import wait_for_the_test

pytestmark = pytest.mark.portability

MESSAGE = "Make the window larger"


class Form(DeskScreen[None]):
    """Two fields, so that a lost or guessed focus shows."""

    def __init__(self) -> None:
        super().__init__()
        self.first, self.second = Input(), Input()

    def compose(self) -> ComposeResult:
        yield Static("The form")
        yield self.first
        yield self.second


class Dialog(DeskDialog[str]):
    # Low enough to leave the form and the message for a small window in view.
    DEFAULT_CSS = "Dialog { align: center bottom; }"

    def __init__(self) -> None:
        super().__init__()
        self.field = Input()

    def compose(self) -> ComposeResult:
        yield Static("The dialog")
        yield self.field


class ClosesItself(Dialog):
    """A dialog whose own background job closes it, as a finished check does."""

    def __init__(self) -> None:
        super().__init__()
        self.job_may_end = Event()

    def on_mount(self) -> None:
        self.job()

    @work(thread=True, description="a job that closes its dialog")
    def job(self) -> None:
        wait_for_the_test(self.job_may_end, "the job of the dialog")
        self.app.call_from_thread(self.dismiss, "done")


async def _form_with_focus_in_second_field(opened: Desk) -> Form:
    form = Form()
    await opened.show(form)
    form.second.focus()
    await opened.type("kept")
    assert (form.first.value, form.second.value) == ("", "kept")
    return form


@pytest.mark.parametrize(("width", "height"), [(115, 34), (116, 33), (80, 24)])
def test_a_window_that_is_too_small_shows_only_the_message(width: int, height: int) -> None:
    async def run() -> None:
        async with desk() as opened:
            await _form_with_focus_in_second_field(opened)
            await opened.resize(width, height)
            assert [line.strip() for line in opened.text.splitlines() if line.strip()] == [
                MESSAGE,
                f"{width} x {height} now, 116 x 34 needed",
                "Nothing is lost. ctrl+c quits.",
            ]

    asyncio.run(run())


def test_the_smallest_window_shows_the_desk() -> None:
    async def run() -> None:
        async with desk(size=(116, 34)) as opened:
            await opened.show(Form())
            assert opened.sees("The form")
            assert not opened.sees(MESSAGE)

    asyncio.run(run())


def test_a_desk_that_starts_too_small_appears_once_there_is_room() -> None:
    async def run() -> None:
        async with desk(size=(80, 24)) as opened:
            await opened.until(lambda: opened.sees(MESSAGE), "the message")
            await opened.resize(120, 36)
            form = Form()
            await opened.show(form)
            await opened.type("a")
            assert form.first.value == "a"

    asyncio.run(run())


def test_typing_does_nothing_while_too_small_and_goes_on_afterwards() -> None:
    async def run() -> None:
        async with desk() as opened:
            form = await _form_with_focus_in_second_field(opened)
            await opened.resize(115, 34)
            await opened.type("lost")
            await opened.press("tab", "enter", "escape", "ctrl+p")
            assert opened.sees(MESSAGE)
            assert not opened.sees("Search for commands")

            await opened.resize(120, 36)
            await opened.type("!")
            assert (form.first.value, form.second.value) == ("", "kept!")

    asyncio.run(run())


def test_one_enlarging_is_enough_after_many_changes_of_a_small_window() -> None:
    async def run() -> None:
        async with desk() as opened:
            form = await _form_with_focus_in_second_field(opened)
            for width, height in ((100, 30), (90, 28), (80, 24), (115, 34)):
                await opened.resize(width, height)
                assert opened.sees(f"{width} x {height} now")
            await opened.resize(120, 36)
            await opened.resize(130, 40)
            assert opened.sees("The form")
            await opened.type("!")
            assert form.second.value == "kept!"

    asyncio.run(run())


class CountingDesk(DeskApp):
    """Counts how often the message opens."""

    messages = 0

    def push_screen(self, screen: Any, *args: Any, **options: Any) -> Any:
        self.messages += isinstance(screen, TooSmall)
        return super().push_screen(screen, *args, **options)


def test_the_message_opens_once_however_often_a_small_window_changes() -> None:
    async def run() -> None:
        app = CountingDesk(settings_file=DEFAULT_CONFIG_PATH)
        async with open_desk(app) as opened:
            await opened.show(Dialog())
            for width, height in ((100, 30), (90, 28), (80, 24)):
                await opened.resize(width, height)
            assert app.messages == 1
            await opened.resize(120, 36)
            await opened.resize(80, 24)
            assert app.messages == 2

    asyncio.run(run())


def test_a_dialog_lets_the_desk_below_show_through() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.show(Form())
            await opened.show(Dialog())
            assert opened.sees("The dialog")
            assert opened.sees("The form")

    asyncio.run(run())


def test_a_dialog_is_still_open_when_the_window_is_large_again() -> None:
    async def run() -> None:
        async with desk() as opened:
            await _form_with_focus_in_second_field(opened)
            dialog = Dialog()
            await opened.show(dialog)
            await opened.resize(90, 30)
            await opened.resize(80, 24)
            await opened.type("lost")
            assert not opened.sees("The dialog")

            await opened.resize(120, 36)
            await opened.resize(130, 40)
            assert opened.sees("The dialog")
            await opened.type("a")
            assert dialog.field.value == "a"

    asyncio.run(run())


def test_commands_are_still_open_when_the_window_is_large_again() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.press("ctrl+p")
            await opened.until(lambda: opened.sees("Search for commands"), "the commands")
            await opened.resize(80, 24)
            assert not opened.sees("Search for commands")
            await opened.resize(120, 36)
            assert opened.sees("Search for commands")

    asyncio.run(run())


def test_a_screen_that_opens_meanwhile_leaves_no_message_behind() -> None:
    """A background job can open a screen while the window is too small."""

    async def run() -> None:
        async with desk() as opened:
            await _form_with_focus_in_second_field(opened)
            await opened.resize(80, 24)
            later = Form()
            await opened.show(later)
            await opened.until(lambda: opened.sees(MESSAGE), "the message over the new screen")
            await opened.resize(120, 36)
            assert opened.sees("The form")
            later.dismiss()
            await opened.until(lambda: opened.sees("kept"), "the first form")
            await opened.type("!")
            assert opened.sees("kept!")

    asyncio.run(run())


def _words(opened: Desk) -> list[str]:
    return [line.strip() for line in opened.text.splitlines() if line.strip()]


def test_a_dialog_that_closes_itself_while_too_small_leaves_the_message() -> None:
    async def run() -> None:
        async with desk() as opened:
            form = await _form_with_focus_in_second_field(opened)
            dialog, answers = ClosesItself(), list[str | None]()
            await opened.show(dialog, answers.append)
            await opened.resize(80, 24)

            dialog.job_may_end.set()
            await opened.app.workers.wait_for_complete()
            await opened.settle()
            assert _words(opened)[0] == MESSAGE
            assert len(_words(opened)) == 3
            await opened.type("lost")

            await opened.resize(120, 36)
            await opened.until(lambda: not opened.sees("The dialog"), "the dialog to close")
            assert opened.sees("The form")
            await opened.type("!")
            assert form.second.value == "kept!"
            assert answers == ["done"]

    asyncio.run(run())


def test_a_dialog_that_closes_itself_below_another_leaves_the_other_open() -> None:
    async def run() -> None:
        async with desk() as opened:
            await _form_with_focus_in_second_field(opened)
            below, above = Dialog(), Dialog()
            answers: list[str | None] = []
            await opened.show(below, answers.append)
            await opened.show(above)
            below.dismiss("first")
            below.dismiss("second")
            await opened.type("a")
            assert above.field.value == "a"

            next_one = Dialog()
            above.dismiss()
            await opened.show(next_one)
            await opened.type("b")
            assert next_one.field.value == "b"
            assert answers == []

            next_one.dismiss()
            await opened.until(lambda: not opened.sees("The dialog"), "all dialogs to close")
            assert answers == ["first"]
            await opened.type("!")
            assert opened.sees("kept!")

    asyncio.run(run())


def test_a_full_screen_that_closes_itself_while_too_small_leaves_the_message() -> None:
    async def run() -> None:
        async with desk() as opened:
            first = await _form_with_focus_in_second_field(opened)
            later = Form()
            await opened.show(later)
            await opened.resize(80, 24)
            later.dismiss()
            await opened.settle()
            assert opened.sees(MESSAGE)

            await opened.resize(120, 36)
            await opened.until(lambda: opened.sees("kept"), "the first form")
            await opened.type("!")
            assert first.second.value == "kept!"

    asyncio.run(run())


def test_a_dialog_that_opens_while_too_small_waits_below_the_message() -> None:
    """A background job can end with a question while the window is too small."""

    async def run() -> None:
        async with desk() as opened:
            await _form_with_focus_in_second_field(opened)
            await opened.resize(80, 24)
            dialog = Dialog()
            await opened.show(dialog)
            await opened.until(lambda: _words(opened)[:1] == [MESSAGE], "only the message")

            await opened.resize(120, 36)
            assert opened.sees("The dialog", "The form")
            await opened.type("a")
            assert dialog.field.value == "a"
            dialog.dismiss()
            await opened.until(lambda: not opened.sees("The dialog"), "the dialog to close")
            await opened.type("!")
            assert opened.sees("kept!")

    asyncio.run(run())


@pytest.mark.parametrize("on_top", [Form, Dialog])
def test_the_message_comes_back_when_something_closes_it_too_early(on_top: type[Any]) -> None:
    """Textual closes whatever is on top when one of its own screens closes itself."""

    async def run() -> None:
        async with desk() as opened:
            screen = on_top()
            await opened.show(screen)
            await opened.resize(80, 24)
            message = opened.app.screen
            await opened.app.pop_screen()
            await opened.until(
                lambda: opened.app.screen is not message and _words(opened)[:1] == [MESSAGE],
                "a new message",
            )
            await opened.resize(120, 36)
            assert opened.app.screen is screen

    asyncio.run(run())


def test_the_message_does_not_offer_to_quit_while_a_task_writes() -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.resize(80, 24)
            assert opened.sees("Nothing is lost. ctrl+c quits.")
            assert opened.app.begin_run() is not None
            waits = "Nothing is lost. You can quit when the task ends."
            await opened.until(lambda: opened.sees(waits), "the other last line")
            assert not opened.sees("ctrl+c")
            opened.app.end_run(None)
            await opened.until(lambda: opened.sees("ctrl+c quits."), "the usual last line")

    asyncio.run(run())


@pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q"])
def test_the_app_can_be_quit_while_too_small(key: str) -> None:
    async def run() -> None:
        async with desk(size=(80, 24)) as opened:
            await opened.until(lambda: opened.sees(MESSAGE), "the message")
            await opened.press(key)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())
