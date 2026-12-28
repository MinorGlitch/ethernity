"""Open one dialog of the desk over an empty Home, and use it the way a person does."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from textual import events
from textual.message import Message
from textual.widgets import Footer, Input, Label

from ethernity.app.desk.app import DeskApp, TaskModels
from ethernity.app.desk.controls import FileTree
from ethernity.app.desk.dialogs import DeskDialog
from ethernity.app.desk.picker import Picker
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import Desk, open_desk, quick_clock


class Host(DeskApp):
    """The desk. It keeps what an entry field tells it, which should be nothing."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        super().__init__(TaskModels.fresh(SettingsTaskState()), clock=clock or quick_clock())
        self.overheard: list[Message] = []

    def on_input_changed(self, event: Input.Changed) -> None:
        self.overheard.append(event)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.overheard.append(event)

    def on_input_blurred(self, event: Input.Blurred) -> None:
        self.overheard.append(event)


class OpenDialog:
    """The dialog on screen, and what it answered."""

    def __init__(self, desk: Desk, host: Host) -> None:
        self.desk = desk
        self.host = host
        self.answers: list[Any] = []

    async def press(self, *keys: str) -> None:
        await self.desk.press(*keys)

    async def type(self, words: str) -> None:
        await self.desk.type(words)

    async def click(self, words: str) -> None:
        await self.desk.click(words)

    def place_of(self, words: str) -> tuple[int, int]:
        """The column and the line where these words begin."""
        lines = enumerate(self.desk.text.splitlines())
        return next((line.index(words), at) for at, line in lines if words in line)

    def click_place(self, place: tuple[int, int]) -> None:
        """Click there now, whatever is there by the time the app takes the click."""
        for kind in (events.MouseDown, events.MouseUp):
            self.host.post_message(kind(None, *place, 0, 0, 1, False, False, False, *place))

    def sees(self, *words: str) -> bool:
        return self.desk.sees(*words)

    def says(self, *words: str) -> bool:
        """Whether the screen shows these words, also when the panel breaks them into lines."""
        text = self.desk.text
        panel = " ".join(" ".join(self.panel_lines(text)).split())
        return all(word in panel or word in text for word in words)

    def panel_lines(self, text: str) -> list[str]:
        """What the panel on the right has of each line of the screen. Empty without a panel."""
        regions = [panel.region for panel in self.host.screen.query(".panel")]
        return [
            line[region.x + 1 : region.right].strip()
            for region in regions
            for line in text.splitlines()
        ]

    async def wait_to_see(self, *words: str) -> None:
        await self.desk.until(lambda: self.sees(*words), " and ".join(map(repr, words)))

    async def wait_for_picker(self, question: str) -> None:
        """Wait for a picker that takes keys.

        Its key for a path is drawn at once, but works only when the picker knows its folder.
        """

        def listed() -> bool:
            screen = self.host.screen
            if not isinstance(screen, Picker):
                return False
            return bool(screen.rows) or screen.empty or screen.refusal is not None

        await self.desk.until(
            lambda: self.sees(question) and listed(), f"the picker for {question!r}"
        )

    async def wait_until_gone(self, words: str) -> None:
        await self.desk.until(lambda: not self.sees(words), f"{words!r} to go")

    async def answer(self) -> Any:
        """Wait for the dialog to close, and give what it closed with."""
        await self.desk.until(lambda: bool(self.answers), "the answer of the dialog")
        (answer,) = self.answers
        return answer

    @property
    def title(self) -> str:
        """What the dialog on top is called. The same words can be on screen behind it."""
        labels = self.host.screen.query(Label)
        return str(labels.first().visual) if labels else ""

    async def wait_for_dialog(self, title: str) -> None:
        """Wait until the dialog with this title is on top, with its keys."""
        await self.desk.until(
            lambda: self.title == title and self.sees(title, "esc close"), f"the dialog {title!r}"
        )

    @property
    def lit(self) -> str | None:
        """The name of the file or folder under the cursor."""
        node = self.host.screen.query_one(FileTree).cursor_node
        return node.data.name if node is not None and node.data is not None else None

    async def wait_to_light(self, name: str) -> None:
        await self.desk.until(lambda: self.lit == name, f"{name!r} to be lit")

    @property
    def keys(self) -> str:
        """The line of keys, with one space between the words."""
        region = self.host.screen.query_one(Footer).region
        (line,) = [line for line in self.desk.text.splitlines() if " esc " in line]
        return " ".join(line[region.x : region.right].split())


@asynccontextmanager
async def open_dialog(
    make: Callable[[], DeskDialog[Any]],
    *,
    size: tuple[int, int] = (120, 36),
    watch: Callable[[Message], None] = lambda _message: None,
) -> AsyncIterator[OpenDialog]:
    """Show the dialog that ``make`` gives. It is made while the app runs, as on a real screen.

    ``watch`` gets every message in the app.
    """
    host = Host()
    async with open_desk(host, size=size, watch=watch) as desk:
        opened = OpenDialog(desk, host)
        dialog = make()
        # The app opens it. Opened from here, its messages would not wake up a waiting test.
        host.call_later(host.push_screen, dialog, opened.answers.append)
        await desk.until(lambda: host.screen is dialog, "the dialog")
        yield opened


def some_records(folder: Path) -> Path:
    """A folder with two folders and three files, one of them inside a folder."""
    records = folder / "records"
    (records / "legal").mkdir(parents=True)
    (records / "letters").mkdir()
    (records / "legal" / "will.pdf").write_bytes(b"w" * 900)
    (records / "keys.kdbx").write_bytes(b"k" * 800)
    (records / "notes.txt").write_bytes(b"n" * 700)
    return records
