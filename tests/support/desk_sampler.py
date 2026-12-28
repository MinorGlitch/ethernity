"""Show the controls of the desk on their own, and all together laid out like New backup.

``stand`` puts one control on an empty screen for a test. ``Sampler`` fills three panels with
made-up data, to compare the controls with the approved picture.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

from textual import events, on
from textual.app import ComposeResult
from textual.message import Message
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, ListView, Tabs, Tree

from ethernity.app.desk.app import DeskApp, TaskModels
from ethernity.app.desk.controls import (
    DocumentList,
    FileTree,
    ValueRow,
)
from ethernity.app.desk.dialogs import DeskScreen
from ethernity.app.desk.key_row import KeyRow
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import Desk
from tests.support.waiting import HANDLED, hear_every_message

_Heard = TypeVar("_Heard", bound=Message)


class Stand(DeskScreen[None]):
    """A few controls below each other. It keeps what they say."""

    def __init__(self, *controls: Widget) -> None:
        super().__init__()
        self.controls = controls
        self.messages: list[Message] = []

    def compose(self) -> ComposeResult:
        yield from self.controls
        yield KeyRow()

    @on(FileTree.Marked)
    @on(FileTree.Chosen)
    @on(Tree.NodeExpanded)
    @on(Tree.NodeCollapsed)
    @on(Tree.NodeSelected)
    @on(Tree.NodeHighlighted)
    @on(ValueRow.Changed)
    @on(ValueRow.Picked)
    @on(DocumentList.DesignStepped)
    @on(ListView.Highlighted)
    @on(ListView.Selected)
    @on(Tabs.TabActivated)
    @on(Button.Pressed)
    def keep(self, message: Message) -> None:
        self.messages.append(message)

    def heard(self, kind: type[_Heard]) -> list[_Heard]:
        return [message for message in self.messages if isinstance(message, kind)]


@dataclass(frozen=True)
class OpenStand:
    """The stand on screen. ``desk`` reads and waits, ``pilot`` has the mouse."""

    screen: Stand
    desk: Desk
    pilot: Pilot[Any]

    async def wait_to_see(self, *words: str) -> None:
        """Wait for words on screen. A failure shows the screen."""
        await self.desk.until(lambda: self.desk.sees(*words), " and ".join(map(repr, words)))

    async def press(self, *keys: str) -> None:
        await self.desk.press(*keys)
        await self.pilot.pause()

    async def click(self, widget: Widget, offset: tuple[int, int] = (0, 0)) -> None:
        await self.pilot.click(widget, offset=offset)
        await self.pilot.pause()

    async def wheel(self, widget: Widget, notches: int) -> None:
        """Turn the mouse wheel over a control: down, or up when it is below 0."""

        kind = events.MouseScrollDown if notches > 0 else events.MouseScrollUp
        x, y = widget.region.center
        for _ in range(abs(notches)):
            self.pilot.app.post_message(
                kind(None, x, y, 0, 0, button=0, shift=False, meta=False, ctrl=False)
            )
            await self.pilot.pause()
            await self.pilot.wait_for_animation()


@asynccontextmanager
async def stand(*controls: Widget, size: tuple[int, int] = (120, 36)) -> AsyncIterator[OpenStand]:
    """Open the desk with only these controls on it."""
    changed = asyncio.Event()

    def note(message: Message) -> None:
        HANDLED.note(message)
        changed.set()

    app = DeskApp(TaskModels.fresh(SettingsTaskState()))
    hear_every_message(note)
    async with app.run_test(size=size, notifications=True, message_hook=note) as pilot:
        desk = Desk(app, pilot, changed)
        screen = Stand(*controls)
        await desk.show(screen)
        # A test reads the stand at once, so all of it is drawn before, the keys too.
        await desk.settle()
        yield OpenStand(screen, desk, pilot)
