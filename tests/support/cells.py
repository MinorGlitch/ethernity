"""Read what a part of the desk draws, cell by cell, without the rest of the screen.

``drawing`` reads a mounted widget. ``read_drawing`` reads strips directly from a renderer.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, NamedTuple, TypeVar

from rich.cells import cell_len
from rich.color import Color as RichColor
from textual import events, on
from textual.app import ComposeResult
from textual.color import Color
from textual.message import Message
from textual.pilot import Pilot
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Button, ListView, Tree

from ethernity.app.desk.execution.progress import KeyTest
from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.pictures.drawing import Drawing as DrawnWidget
from ethernity.app.desk.pictures.page import Document, Look, PassphraseLook
from ethernity.app.desk.pictures.press import TestFacts
from ethernity.app.desk.pictures.wall import PaperState, Pile
from ethernity.app.desk.printing.page_sketch import PageSketch
from ethernity.app.desk.widgets.controls import DocumentList, FileTree, ValueRow
from ethernity.app.desk.widgets.dialogs import DeskScreen
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.jobs.shared.documents import DocumentKind
from tests.support.desk import Desk, ScreenHost, open_desk

SAMPLE_PAGE = PageSketch(
    width_mm=210,
    height_mm=297,
    title="MAIN DOCUMENT",
    page_number=1,
    page_count=None,
    paper="#ffffff",
    ink="#000000",
    subtitle_ink="#9c7f49",
    rule="#000000",
)


@dataclass(frozen=True)
class Drawing:
    """What a drawing shows: two colours for each cell, one above the other, and the letters."""

    halves: list[list[str]]
    letters: list[str]

    def colours(self) -> set[str]:
        return {colour for row in self.halves for colour in row}


def drawing(widget: Widget) -> Drawing:
    """Read a drawing from the lines it gives to Textual."""
    return read_drawing(widget.render_line(y) for y in range(widget.size.height))


def read_drawing(strips: Iterable[Strip]) -> Drawing:
    halves: list[list[str]] = []
    letters: list[str] = []
    for strip in strips:
        upper: list[str] = []
        lower: list[str] = []
        for text, style, _ in strip:
            assert style is not None
            ground = _hex(style.bgcolor)
            for letter in text:
                upper.append(_hex(style.color) if letter == "▀" else ground)
                lower.append(ground)
        halves += [upper, lower]
        letters.append(strip.text.replace("▀", " "))
    return Drawing(halves, letters)


def _hex(colour: RichColor | None) -> str:
    assert colour is not None
    return colour.get_truecolor().hex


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
    @on(ValueRow.Changed)
    @on(ValueRow.Picked)
    @on(DocumentList.DesignStepped)
    @on(ListView.Highlighted)
    @on(ListView.Selected)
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
    app = ScreenHost()
    async with open_desk(app, size=size) as desk:
        screen = Stand(*controls)
        await desk.show(screen)
        # A test reads the stand at once, so all of it is drawn before, the keys too.
        await desk.settle()
        yield OpenStand(screen, desk, desk.pilot)


PAPER, INK = "#fbf6ef", "#0b1a26"
PAGE = replace(SAMPLE_PAGE, paper=PAPER, ink=INK, rule=None)
# The room that the run screen has for these pictures in windows of 116x34, 120x36, 205x54.
SMALL_ROOM, USUAL_ROOM, LARGE_ROOM = (61, 27), (65, 29), (150, 47)
# Longer than anything takes to ease.
LONG = 10.0

_LABELS: dict[DocumentKind, tuple[str, str]] = {
    "backup": ("Backup", "Backup"),
    "guide": ("Recovery guide", "Guide"),
    "inventory": ("Inventory", "Inventory"),
    "sheet": ("Shard", "Shard"),
    "signing_sheet": ("Signing-key shard", "Key"),
    "kit": ("Recovery kit", "Kit"),
}


def pile(
    kind: DocumentKind, pages: int = 1, state: PaperState = "checked", number: int | None = None
) -> Pile:
    after = "" if number is None else f" {number}"
    label, short_label = (name + after for name in _LABELS[kind])
    document = Document(kind=kind, page=PAGE, name=short_label.upper(), pages=pages)
    return Pile(document=document, label=label, short_label=short_label, state=state)


FILES = (("deed.pdf", 3000), ("letter.txt", 1200))


def key_test(
    read: int = 0,
    *,
    sheets: int = 3,
    needed: int = 2,
    key: bool = False,
    is_open: bool = False,
    failed: bool = False,
    files: Sequence[tuple[str, int]] = FILES,
) -> TestFacts:
    """What the run screen gives when the first ``read`` sheets were read."""

    return TestFacts(
        backup=pile("backup", 9),
        sheets=tuple(pile("sheet", number=number) for number in range(1, sheets + 1)),
        parts=KeyTest(tuple(range(1, read + 1))).parts(sheets, needed),
        key_is_back=key,
        backup_is_open=is_open,
        failed=failed,
        files=tuple(files),
    )


def passphrase_test(*, is_open: bool = False, failed: bool = False) -> TestFacts:
    """A backup without sheets."""
    return key_test(sheets=0, needed=0, is_open=is_open, failed=failed)


class Cell(NamedTuple):
    """One cell: the colours of its two halves, and the letter on it with its colour.

    The second cell of a wide letter has an empty ``letter``, a cell without one has a space.
    """

    upper: str
    lower: str
    letter: str = " "
    ink: str = ""


Cells = list[list[Cell]]


def cells_of(strips: Iterable[Strip]) -> Cells:
    """Lay out the letters as a terminal does. Every line must be as long as it says it is."""

    return [_cells_of_line(strip) for strip in strips]


def _cells_of_line(strip: Strip) -> list[Cell]:
    cells: list[Cell] = []
    for text, style, _ in strip:
        assert style is not None and style.bgcolor is not None
        ground = style.bgcolor.get_truecolor().hex
        ink = style.color.get_truecolor().hex if style.color else ""
        for letter in text:
            wide = cell_len(letter)
            if letter == "▀":
                cells.append(Cell(ink, ground))
            elif letter == " ":
                cells.append(Cell(ground, ground))
            elif wide:
                cells.append(Cell(ground, ground, letter, ink))
                cells += [Cell(ground, ground, "", ink)] * (wide - 1)
            else:
                cells[-1] = cells[-1]._replace(letter=cells[-1].letter + letter)
    assert len(cells) == strip.cell_length, f"{len(cells)} cells, not {strip.cell_length}"
    return cells


def hex_of(colour: Color) -> str:
    return colour.rich_color.get_truecolor().hex


def draw(picture: DrawnWidget, size: tuple[int, int]) -> Cells:
    """Draw it as it is at this moment into a room of this size."""

    look = picture.wall_look()
    canvas = Canvas(*size, look.page.ground)
    picture.draw(canvas, *size, look)
    cells = cells_of(canvas.strips())
    assert [len(line) for line in cells] == [size[0]] * size[1]
    return cells


class HeldClock:
    """A clock that stands still until the test moves it."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


PAGE_LOOK = Look(*map(Color.parse, ("#0e1017", "#f2efe8", "#1d1f27", "#7a819b")))
WARNING = PassphraseLook(Color.parse("#ff9a6c"), PAGE_LOOK.ink)
__all__ = [
    "Cell",
    "Cells",
    "Drawing",
    "HeldClock",
    "LARGE_ROOM",
    "LONG",
    "OpenStand",
    "PAGE",
    "PAGE_LOOK",
    "PAPER",
    "SAMPLE_PAGE",
    "SMALL_ROOM",
    "Stand",
    "USUAL_ROOM",
    "WARNING",
    "cells_of",
    "draw",
    "drawing",
    "hex_of",
    "key_test",
    "passphrase_test",
    "pile",
    "read_drawing",
    "stand",
]
