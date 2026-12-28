"""Read what the pictures of a run and of a test draw, cell by cell, at a time of one's own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from typing import NamedTuple

from rich.cells import cell_len
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region
from textual.strip import Strip

from ethernity.app.desk.drawing import Drawing
from ethernity.app.desk.pictures import Canvas, Document, PaperState, Pile
from ethernity.app.desk.press import TestedFile, TestFacts
from ethernity.tasks.models import DocumentKind
from ethernity.tasks.run_progress import KeyTest
from tests.support.desk import SamplePage
from tests.support.desk_sampler import OpenStand, stand

PAPER, INK = "#fbf6ef", "#0b1a26"
PAGE = SamplePage(paper=PAPER, ink=INK, rule=None)
# The room that the run screen has for these pictures in windows of 116x34, 120x36, 116x60, 205x54.
SMALL_ROOM, USUAL_ROOM, HIGH_ROOM, LARGE_ROOM = (61, 27), (65, 29), (61, 53), (150, 47)
EVERY_ROOM = [SMALL_ROOM, USUAL_ROOM, HIGH_ROOM, LARGE_ROOM]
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


FILES = (TestedFile("deed.pdf", 3000), TestedFile("letter.txt", 1200))


def key_test(
    read: int = 0,
    *,
    sheets: int = 3,
    needed: int = 2,
    key: bool = False,
    is_open: bool = False,
    failed: bool = False,
    files: Sequence[TestedFile] = FILES,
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


ONE_READ, ALL_READ = key_test(1), key_test(2)
KEY_BACK, OPENED = key_test(2, key=True), key_test(2, key=True, is_open=True)
# Every moment of a test that passes, in its order.
MOMENTS = (key_test(0), ONE_READ, ALL_READ, KEY_BACK, OPENED)


class Cell(NamedTuple):
    """One cell: the colours of its two halves, and the letter on it with its colour.

    The second cell of a wide letter has an empty ``letter``, a cell without one has a space.
    """

    upper: str
    lower: str
    letter: str = " "
    ink: str = ""
    bold: bool = False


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
                cells.append(Cell(ground, ground, letter, ink, bool(style.bold)))
                cells += [Cell(ground, ground, "", ink, bool(style.bold))] * (wide - 1)
            else:
                cells[-1] = cells[-1]._replace(letter=cells[-1].letter + letter)
    assert len(cells) == strip.cell_length, f"{len(cells)} cells, not {strip.cell_length}"
    return cells


def text_of(line: Iterable[Cell]) -> str:
    return "".join(cell.letter for cell in line)


def words_of(cells: Cells) -> str:
    return "\n".join(map(text_of, cells))


def places_of(cells: Cells, is_wanted: Callable[[str], bool]) -> list[Region]:
    """The places with a wanted colour that hang together, in cells across and half lines down."""

    halves = [
        half for row in cells for half in zip(*[(c.upper, c.lower) for c in row], strict=True)
    ]
    left = {(x, y) for y, row in enumerate(halves) for x, half in enumerate(row) if is_wanted(half)}
    places = []
    while left:
        near, place = [left.pop()], []
        while near:
            x, y = near.pop()
            place.append((x, y))
            beside = left & {(x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)}
            left -= beside
            near += beside
        xs, ys = zip(*place, strict=True)
        places.append(Region.from_corners(min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    return sorted(places, key=lambda place: (place.y, place.x))


def letters_in(cells: Cells, place: Region) -> str:
    """The letters inside such a place."""

    lines = cells[place.y // 2 : (place.bottom + 1) // 2]
    return "".join(text_of(line[place.x : place.right]) for line in lines)


def halves_in(cells: Cells, place: Region) -> list[str]:
    """The colours inside such a place, half line by half line."""

    return [
        cells[y // 2][x].lower if y % 2 else cells[y // 2][x].upper
        for y in range(place.y, place.bottom)
        for x in range(place.x, place.right)
    ]


def hex_of(colour: Color) -> str:
    return colour.rich_color.get_truecolor().hex


def brightness(colour: str) -> float:
    return Color.parse(colour).brightness


def draw(picture: Drawing, size: tuple[int, int]) -> Cells:
    """Draw it as it is at this moment into a room of this size."""

    look = picture.wall_look()
    canvas = Canvas(*size, look.page.ground)
    picture.draw(canvas, *size, look)
    cells = cells_of(canvas.strips())
    assert [len(line) for line in cells] == [size[0]] * size[1]
    return cells


@asynccontextmanager
async def on_screen(
    picture: Drawing, room: tuple[int, int] = USUAL_ROOM, *, animations: bool = True
) -> AsyncIterator[OpenStand]:
    """Put one picture into a room of this size."""

    holder = Container(picture)
    holder.styles.width, holder.styles.height = room
    async with stand(holder, size=(max(room[0], 116), max(room[1] + 1, 34))) as opened:
        if not animations:
            opened.desk.app.animation_level = "none"
        yield opened


__all__ = [
    "ALL_READ",
    "HIGH_ROOM",
    "KEY_BACK",
    "MOMENTS",
    "ONE_READ",
    "OPENED",
    "INK",
    "LARGE_ROOM",
    "LONG",
    "PAGE",
    "PAPER",
    "EVERY_ROOM",
    "SMALL_ROOM",
    "USUAL_ROOM",
    "Cell",
    "Cells",
    "brightness",
    "cells_of",
    "draw",
    "halves_in",
    "hex_of",
    "key_test",
    "letters_in",
    "on_screen",
    "passphrase_test",
    "pile",
    "places_of",
    "text_of",
    "words_of",
]
