"""Drive the desk the way a person does: by keys, by the words on screen and by clicks on them.

A test names what the user does. It never needs the name of a widget. Each verb returns when its
own outcome can be seen, so tests only wait themselves when waiting is what they are about.

``open_dialog`` opens one dialog over Home.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from itertools import count
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from rich.color import blend_rgb
from textual import events, on
from textual._compositor import InlineUpdate
from textual._context import message_hook
from textual.keys import _character_to_key
from textual.message import Message
from textual.pilot import Pilot
from textual.screen import Screen
from textual.strip import Strip
from textual.widgets import Button, Footer, Input, Label

from ethernity.app import output_paths
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.execution.outcome import RunEnding, RunResult
from ethernity.app.desk.help import Help
from ethernity.app.desk.pictures.fan import Fan, PageFan
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.screens.backup import Backup
from ethernity.app.desk.screens.kit import Kit
from ethernity.app.desk.screens.opened import OpenDesk
from ethernity.app.desk.screens.run import RunScreen
from ethernity.app.desk.settings import Settings
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.controls import FileTree
from ethernity.app.desk.widgets.dialogs import DeskDialog
from ethernity.app.desk.widgets.picker import Picker
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.waiting import PATIENCE, pilot_clock

# The smallest window that shows the desk. Written out here, so that a change of it is noticed.
_COLUMNS, _LINES = 116, 34
_TOO_SMALL = "Make the window larger"

_LOOK_AGAIN = 0.2  # seconds a waiting test trusts "nothing changed" before it looks again


def quick_clock() -> Callable[[], float]:
    """A clock that is a second further at each look, so that no press comes too early."""
    return count().__next__


class Desk:
    """One open desk, as a user sees it."""

    def __init__(self, app: DeskApp, pilot: Pilot[Any], changed: asyncio.Event) -> None:
        self.app = app
        self.pilot = pilot
        self._changed = changed

    # Moving about

    async def quit(self) -> None:
        await self.press("ctrl+c")
        await self.until(lambda: self.closed, "the desk to close")

    async def resize(self, width: int, height: int) -> None:
        await self.pilot.resize_terminal(width, height)
        too_small = width < _COLUMNS or height < _LINES
        # A window that was too small before says so already: only its numbers are new.
        told = f"{width} x {height} now"
        await self.until(
            lambda: (
                self.app.screen.size == (width, height)
                and self.sees(_TOO_SMALL) == too_small
                and (self.sees(told) or not too_small)
            ),
            f"the desk at {width}x{height}",
        )

    async def shrink(self, width: int, height: int) -> None:
        """Make the window too small while a dialog is open that stays in one."""
        await self.pilot.resize_terminal(width, height)
        await self.until(lambda: self.app.size == (width, height), f"the window {width}x{height}")

    async def show(self, screen: Screen[Any], answer: Callable[[Any], None] | None = None) -> None:
        """Open a screen that the test brings along. ``answer`` takes what it closes with."""
        await self.app.push_screen(screen, answer)
        await self.until(lambda: screen.size == self.app.size, "the test's own screen")

    # Making a backup

    async def open_new_backup(self) -> None:
        await self.press("n")
        await self.until(lambda: self.lit_file is not None, "the files of New backup")

    async def light(self, name: str) -> None:
        """Move the cursor to a file or folder in the current tree."""
        await self.press("home")
        for _ in range(50):
            if self.lit_file == name:
                return
            await self.press("down")
        raise AssertionError(f"{name!r} is not in the list. Screen:\n{self.text}")

    async def mark(self, *names: str) -> None:
        """Toggle each mark on New backup and wait for the task to change."""
        for name in names:
            await self.light(name)
            marked = self.tasks.backup.marked
            await self.press("space")
            await self.until(
                lambda marked=marked: self.tasks.backup.marked != marked, f"the mark of {name!r}"
            )

    async def review(self) -> None:
        """Go on to the last look, and wait until the run can be started."""
        await self.press("r")
        await self.until(lambda: self.sees("Create this backup?", "enter go"), "the last look")

    async def create(self) -> None:
        """Start the run from the last look."""
        await self.press("enter")
        await self.until(lambda: self.app.busy or self.result is not None, "the run")

    async def ask_to_quit_while_the_button_acts(self, key: str) -> None:
        """Press the button with the focus and a key that quits, so that quitting is quicker.

        How quick the press is differs from one machine to the next, so this sends it itself, to
        the screen that had the button, after the app has taken the key.
        """
        screen, button = self.app.screen, self.app.screen.focused
        assert isinstance(button, Button)
        await self.press(key)
        screen.post_message(Button.Pressed(button))
        await self.pilot.pause()

    @property
    def lit_file(self) -> str | None:
        trees = self.app.screen.query(FileTree)
        node = trees.first().cursor_node if trees else None
        return node.data.name if node is not None and node.data is not None else None

    # What the user can see, and the typed facts the app offers

    def rows(self) -> list[Strip]:
        """Read the composited terminal rows, including dialogs over earlier screens."""
        update = self.app.screen._compositor.render_inline(
            self.app.size, self.app._background_screens
        )
        assert isinstance(update, InlineUpdate)
        return update.strips

    @property
    def text(self) -> str:
        return "\n".join(row.text.rstrip() for row in self.rows())

    @property
    def colours(self) -> set[str]:
        return {
            colour.get_truecolor().hex
            for row in self.rows()
            for _, style, _ in row
            if style
            for colour in (style.color, style.bgcolor)
            if colour is not None and not colour.is_default
        }

    def colours_of(self, words: str) -> tuple[str, str]:
        """The foreground and background of a phrase in a single styled run."""
        (style,) = [
            style for row in self.rows() for text, style, _ in row if words.lower() in text.lower()
        ]
        assert style and style.color and style.bgcolor
        ink, ground = style.color.get_truecolor(), style.bgcolor.get_truecolor()
        if style.reverse:
            ink, ground = ground, ink
        if style.dim:
            ink = blend_rgb(ink, ground, 0.4)
        return ink.hex, ground.hex

    def sees(self, *words: str) -> bool:
        text = self.text
        return all(word in text for word in words)

    @property
    def shows_help(self) -> bool:
        return isinstance(self.app.screen, Help)

    @property
    def open_task(self) -> str | None:
        """The task on top, whatever its screen looks like. None on Home and in a dialog."""
        screen = self.app.screen
        if isinstance(screen, OpenDesk):
            return screen.tab
        kinds = {Backup: "backup", Kit: "kit", Settings: "settings"}
        return next((name for kind, name in kinds.items() if isinstance(screen, kind)), None)

    @property
    def closed(self) -> bool:
        return self.app.return_code is not None

    @property
    def tasks(self) -> TaskModels:
        return self.app.tasks

    @property
    def result(self) -> RunResult | None:
        return self.app.result

    @property
    def fan(self) -> Fan | None:
        """The papers on Home. None until they are drawn."""
        return self.app.screen.query_one(PageFan).fan

    async def wait_for_picker(self, question: str) -> None:
        """Wait for a picker that takes keys.

        Its key for a path is drawn at once, but works only when the picker knows its folder.
        """

        def listed() -> bool:
            screen = self.app.screen
            if not isinstance(screen, Picker):
                return False
            return screen.refusal is not None or any(tree.listed for tree in screen.query(FileTree))

        await self.until(lambda: self.sees(question) and listed(), f"the picker for {question!r}")

    async def settle(self) -> None:
        """Wait until the screen stops changing. Only for pictures: a test waits for an outcome."""
        before = None
        try:
            async with asyncio.timeout(PATIENCE):
                while (now := self.text) != before:
                    before = now
                    await self.pilot.pause()
        except TimeoutError:
            raise AssertionError(
                f"The screen still changes after {PATIENCE} seconds. Screen:\n{self.text}"
            ) from None

    async def until(
        self, condition: Callable[[], bool], what: str, *, timeout: float = PATIENCE
    ) -> None:
        """Wait for a condition, looking again each time the app has handled a message."""
        try:
            async with asyncio.timeout(timeout):
                while True:
                    self._changed.clear()
                    if condition():
                        return
                    if self.closed:
                        break
                    await self._next_look()
        except TimeoutError:
            # The time can end while the app is still at work, between two looks.
            if condition():
                return
            raise AssertionError(f"Timed out waiting for {what}. Screen:\n{self.text}") from None
        raise AssertionError(f"The desk closed while a test waited for {what}.")

    async def _next_look(self) -> None:
        """Wait for the next message, but not for ever: the screen is laid out when the app goes
        idle, and that can come after the last message a test was told about."""
        with suppress(TimeoutError):
            async with asyncio.timeout(_LOOK_AGAIN):
                await self._changed.wait()
        await self.pilot.pause()

    async def press(self, *keys: str) -> None:
        """Press keys. Only for tests about keys."""
        await self.pilot.press(*keys)

    async def press_at_once(self, *keys: str) -> None:
        """Press keys so fast that all of them arrive before the first one has done anything."""
        for key in keys:
            self.app.post_message(events.Key(key, None))
        await self.pilot.pause()

    async def type(self, words: str) -> None:
        """Type into a field, as fast as it goes. Each letter is a key of its own.

        A press waits until the app has nothing to do, which is a tenth of a second, or two seconds
        while the app works in the background. The last letter alone waits for that.
        """
        for letter in words[:-1]:
            key = letter if letter.isalnum() else _character_to_key(letter)
            event = events.Key(key, letter)
            event.set_sender(self.app)
            self.app.post_message(event)
        await self.press(*words[-1:])

    async def click(self, words: str) -> None:
        """Click on words. They must stand by themselves, in one style, exactly once."""
        await self.pilot.click(offset=self._place(words))

    async def click_at_once(self, *words: str) -> None:
        """Click so fast that all clicks arrive before the first one has done anything."""
        for column, line in [self._place(each) for each in words]:
            for kind, button in (
                (events.MouseMove, 0),
                (events.MouseDown, 1),
                (events.MouseUp, 1),
            ):
                self.app.post_message(
                    kind(None, column, line, 0, 0, button, False, False, False, column, line)
                )
        await self.pilot.pause()

    def _place(self, words: str) -> tuple[int, int]:
        places = []
        for y, row in enumerate(self.rows()):
            x = 0
            for segment in row:
                text = segment.text
                if text.strip() == words:
                    places.append((x + len(text) - len(text.lstrip()), y))
                x += segment.cell_length
        if len(places) != 1:
            raise AssertionError(f"{words!r} is there {len(places)} times. Screen:\n{self.text}")
        return places[0]


@asynccontextmanager
async def open_desk(
    app: DeskApp,
    *,
    size: tuple[int, int] = (120, 36),
    watch: Callable[[Message], None] = lambda _message: None,
) -> AsyncIterator[Desk]:
    """Drive an app that the test made itself. ``watch`` gets every message in it."""
    changed = asyncio.Event()

    def note(message: Message) -> None:
        watch(message)
        changed.set()

    # Screens pushed by the test inherit its context, not the app task's.
    token = message_hook.set(note)
    try:
        # Viewer actions run in threads, including while the app is shutting down.
        with pilot_clock(), patch.object(output_paths, "_open") as viewer:
            async with app.run_test(size=size, notifications=True, message_hook=note) as pilot:
                yield Desk(app, pilot, changed)
            viewer.assert_not_called()
    finally:
        message_hook.reset(token)


@asynccontextmanager
async def desk(
    *,
    size: tuple[int, int] = (120, 36),
    settings_file: Path | None = None,
    tasks: TaskModels | None = None,
) -> AsyncIterator[Desk]:
    """Open the desk. Without a settings file it starts on built-in settings, never on yours.

    ``tasks`` holds prepared task models, so that a test need not enter everything first.
    """
    with TemporaryDirectory() as folder:
        if settings_file is None:
            settings_file = Path(folder) / "config.toml"
            copyfile(DEFAULT_CONFIG_PATH, settings_file)
        app = DeskApp(tasks, settings_file=settings_file, clock=quick_clock())
        async with open_desk(app, size=size) as opened:
            yield opened


class Host(DeskApp):
    """The desk. It keeps what an entry field tells it, which should be nothing."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        super().__init__(TaskModels.fresh(SettingsTaskState()), clock=clock or quick_clock())
        self.overheard: list[Message] = []

    @on(Input.Changed)
    @on(Input.Submitted)
    @on(Input.Blurred)
    def note_input(self, event: Input.Changed | Input.Submitted | Input.Blurred) -> None:
        self.overheard.append(event)


class ScreenHost(Host):
    """For isolated screens. Dialogs and navigation tests keep Home underneath."""

    def get_default_screen(self) -> Screen[None]:
        return Screen()


class OpenDialog:
    """The dialog on screen, and what it answered."""

    def __init__(self, desk: Desk, host: Host) -> None:
        self.desk = desk
        self.host = host
        self.answers: list[Any] = []

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    async def press(self, *keys: str) -> None:
        await self.desk.press(*keys)

    async def type(self, words: str) -> None:
        await self.desk.type(words)

    async def click(self, words: str) -> None:
        await self.desk.click(words)

    def place_of(self, words: str) -> tuple[int, int]:
        """The column and the line where these words begin."""
        return next(
            (row.index_to_cell_position(row.text.index(words)), y)
            for y, row in enumerate(self.desk.rows())
            if words in row.text
        )

    def click_place(self, place: tuple[int, int]) -> None:
        """Click there now, whatever is there by the time the app takes the click."""
        for kind in (events.MouseDown, events.MouseUp):
            self.host.post_message(kind(None, *place, 0, 0, 1, False, False, False, *place))

    def sees(self, *words: str) -> bool:
        return self.desk.sees(*words)

    def says(self, *words: str) -> bool:
        """Whether the screen shows these words, also when the panel breaks them into lines."""
        rows = self.desk.rows()
        text = "\n".join(row.text.rstrip() for row in rows)
        panel = " ".join(" ".join(self.panel_lines(rows)).split())
        return all(word in panel or word in text for word in words)

    def panel_lines(self, rows: list[Strip]) -> list[str]:
        """What the panel on the right has of each line of the screen. Empty without a panel."""
        regions = [panel.region for panel in self.host.screen.query(".panel")]
        return [
            row.crop(region.x + 1, region.right).text.strip() for region in regions for row in rows
        ]

    async def wait_to_see(self, *words: str, timeout: float = PATIENCE) -> None:
        await self.desk.until(
            lambda: self.sees(*words), " and ".join(map(repr, words)), timeout=timeout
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
        return self.desk.lit_file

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
        await desk.show(make(), opened.answers.append)
        yield opened


def contents(folder: Path) -> dict[str, bytes]:
    """The relative paths and complete bytes of a folder used in a real desk run."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


def some_records(folder: Path) -> Path:
    """A folder with two folders and three files, one of them inside a folder."""
    records = folder / "records"
    (records / "legal").mkdir(parents=True)
    (records / "letters").mkdir()
    (records / "legal" / "will.pdf").write_bytes(b"w" * 900)
    (records / "keys.kdbx").write_bytes(b"k" * 800)
    (records / "notes.txt").write_bytes(b"n" * 700)
    return records


__all__ = [
    "Desk",
    "Host",
    "ScreenHost",
    "OpenDialog",
    "desk",
    "open_desk",
    "open_dialog",
    "quick_clock",
    "some_records",
]
