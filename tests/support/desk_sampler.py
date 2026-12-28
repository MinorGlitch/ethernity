"""Show the controls of the desk on their own, and all together laid out like New backup.

``stand`` puts one control on an empty screen for a test. ``Sampler`` fills three panels with
made-up data, to compare the controls with the approved picture.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Button, Footer, Label, ListView, Static, Tabs, Tree

from ethernity.app.desk.app import DeskApp, TaskModels
from ethernity.app.desk.controls import (
    DocumentList,
    FileTree,
    LoudButton,
    ValueList,
    ValueRow,
)
from ethernity.app.desk.dialogs import DeskScreen
from ethernity.app.desk.pictures import Document, PageView
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.file_scan import FileRow, with_shares
from ethernity.tasks.page_plan import DocumentRow
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.settings import SettingsTaskState
from tests.support.calm import HANDLED, hear_every_message
from tests.support.desk import Desk

_Heard = TypeVar("_Heard", bound=Message)


class Stand(DeskScreen[None]):
    """A few controls below each other. It keeps what they say."""

    def __init__(self, *controls: Widget) -> None:
        super().__init__()
        self.controls = controls
        self.messages: list[Message] = []

    def compose(self) -> ComposeResult:
        yield from self.controls
        yield Footer(show_command_palette=False)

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


def _file(name: str, size: int, folder: str = "", *, marked: bool = True) -> FileRow:
    return FileRow(
        key=f"/records/{folder}{name}",
        name=name,
        folder=False,
        size=size,
        marked="yes" if marked else "no",
    )


_LEGAL = "/records/legal"
_ALL_FILES = with_shares(
    (
        FileRow(
            key="/records/letters-to-the-kids",
            name="letters-to-the-kids",
            folder=True,
            size=31_400,
            count=9,
        ),
        FileRow(key=_LEGAL, name="legal", folder=True, size=38_900, count=5, marked="yes"),
        FileRow(
            key="/records/photos",
            name="photos",
            folder=True,
            size=4_400_000_000,
            count=812,
            problem="too big",
        ),
        _file("accounts.kdbx", 11_300),
        _file("gpg-secret-key.asc", 5_200),
        _file("house-inventory.csv", 7_700, marked=False),
        _file("recovery-codes.txt", 1_400),
        FileRow(
            key="/records/scan-of-passport.tiff",
            name="scan-of-passport.tiff",
            folder=False,
            size=48_200_000,
            problem="too big",
        ),
        _file("deed-14-elm-street.pdf", 14_200, "legal/"),
        _file("life-insurance.pdf", 9_800, "legal/"),
        _file("power-of-attorney.pdf", 5_900, "legal/"),
        _file("trust.pdf", 4_100, "legal/"),
        _file("will-2026.pdf", 4_900, "legal/"),
    ),
    opened={_LEGAL},
)
FILES = _ALL_FILES[:8]
FILES_INSIDE = {_LEGAL: _ALL_FILES[8:]}


def _choice(key: str, label: str, value: str) -> ChoiceRow:
    return ChoiceRow(
        key=key, label=label, value=value, changed=False, can_go_down=True, can_go_up=True
    )


KEY_CHOICES = (
    _choice("sheets", "Shards", "3"),
    _choice("needed", "Needed", "2"),
    "",
    _choice("passphrase", "Passphrase", "24 words"),
    _choice("signing_key", "Signing key", "in the backup"),
)
OPTIONS = (
    "Paper",
    replace(_choice("base_dir", "Keep paths from", "[2026] taxes"), kind="pick", changed=True),
    ChoiceRow(
        key="qr_density",
        label="QR code density",
        value="512 bytes",
        hint="More: fewer pages, finer codes",
        changed=False,
        can_go_down=True,
        can_go_up=False,
    ),
    replace(_choice("sheets", "Shards", "5"), changed=True, hint="Any 3 open it"),
)
DOCUMENTS = (
    DocumentRow(kind="backup", name="Backup", pages=14),
    DocumentRow(kind="guide", name="Recovery guide", pages=54),
    DocumentRow(kind="inventory", name="Inventory", pages=2),
    DocumentRow(kind="sheet", name="Shards", pages=3),
)


MAIN_DOCUMENT = Document(
    kind="backup",
    page=page_sketch("sentinel", "A4", PrintedDocument("backup"), 1, 14),
    name="MAIN",
    pages=14,
)


class Sampler(DeskScreen[None]):
    """New backup, as in the approved picture, without anything behind it."""

    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "home", "home"),
        Binding("question_mark", "help", "help"),
    ]
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (150, "-wide")]
    CSS = """
    Sampler {
        &.-wide .prints {
            width: 56;
        }
        .masthead {
            height: 1;
            padding: 0 0 0 1;
        }
        .masthead Label {
            width: auto;
        }
        .mark {
            padding: 0 1 0 0;
            color: $accent;
            text-style: bold;
        }
        .app {
            text-style: bold;
        }
        .divider {
            padding: 0 2;
            color: $dim;
        }
        .where {
            width: 1fr;
            margin: 0 1 1 1;
            padding: 0 0 0 2;
            color: $dim;
        }
        .panels {
            height: 1fr;
            margin: 0 1;
        }
        .left {
            width: 1fr;
            padding: 0 1 0 0;
        }
        .slab {
            padding: 1 0;
        }
        .slab-head {
            padding: 0 2 0 1;
        }
        .prints .slab-head {
            padding: 0 2 0 1;
        }
        .key {
            height: 10;
            margin: 1 0 0 0;
        }
        .prints {
            width: 42;
        }
        FileTree {
            height: 1fr;
        }
        .facts {
            width: 39;
            padding: 0 0 0 2;
        }
        .cards {
            height: 5;
        }
        .card {
            width: 6;
            height: 4;
            margin: 0 2 0 0;
            color: $ink;
            background: $paper;
            border-top: outer $doc-sheet;
            text-align: center;
            text-style: bold;
        }
        .card.spare {
            opacity: 40%;
        }
        .quiet {
            width: 1fr;
            color: $muted;
        }
        .key ValueList {
            width: 35;
        }
        PageView {
            margin: 0 0 1 0;
        }
        .prints DocumentList {
            margin: 0 1 0 0;
        }
        .bar {
            height: 3;
            margin: 1 1;
            background: $raised;
            border-left: wide $raised;
        }
        .bar:focus-within {
            border-left: wide $accent;
        }
        .bar Label {
            width: auto;
            margin: 1 0;
            padding: 0 0 0 1;
        }
        .ready {
            color: $success;
            text-style: bold;
        }
        .loud-words {
            text-style: bold;
        }
        .bar .arrow {
            margin: 1 0 1 3;
            color: $accent;
            text-style: bold;
        }
        .bar .aside-words {
            width: 1fr;
            padding: 0 0 0 2;
            color: $muted;
        }
    }
    """

    def compose(self) -> ComposeResult:
        with Horizontal(classes="masthead"):
            yield Label("∞", classes="mark")
            yield Label("ethernity", classes="app")
            yield Label("›", classes="divider")
            yield Label("New backup")
        yield Label(
            "/visual-fixtures/family-records/long-archive-name-for-responsive-layout-testing/",
            classes="where",
        )
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                yield from self._files()
                yield from self._key()
            with Vertical(classes="slab prints"):
                yield from self._head("Prints", "Sentinel A4")
                page = PageView()
                page.document, page.planned = MAIN_DOCUMENT, True
                yield page
                documents = DocumentList()
                documents.documents = DOCUMENTS
                yield documents
        with Horizontal(classes="bar"):
            yield Label("✓", classes="ready")
            yield Label("6 PDFs, about 73 pages", classes="loud-words")
            yield Label("→", classes="arrow")
            yield Label("backup-‹id›/", classes="loud-words")
            yield Label("new folder here", classes="aside-words")
            yield LoudButton("Review pages", shortcut="r")
        yield Footer(show_command_palette=False)

    def _head(self, title: str, fact: str) -> ComposeResult:
        with Horizontal(classes="slab-head"):
            yield Label(title, classes="slab-title")
            yield Label(fact, classes="slab-fact")

    def _files(self) -> ComposeResult:
        with Vertical(classes="slab"):
            yield from self._head("Files", "8 files, [bold $foreground]56.8 KB[/]")
            tree = FileTree()
            tree.rows, tree.inside = FILES, FILES_INSIDE
            yield tree

    def _key(self) -> ComposeResult:
        with Vertical(classes="slab key"):
            yield from self._head("Key", "")
            with Horizontal():
                with Vertical(classes="facts"):
                    with Horizontal(classes="cards"):
                        yield Static("1", classes="card")
                        yield Static("2", classes="card")
                        yield Static("3", classes="card spare")
                    yield Label(
                        "pages + [bold $foreground]any 2 shards[/] open it", classes="quiet"
                    )
                values = ValueList()
                values.rows = KEY_CHOICES
                yield values

    # These keys are only here for the line at the bottom.

    def action_more_options(self) -> None: ...

    def action_home(self) -> None: ...

    def action_help(self) -> None: ...
