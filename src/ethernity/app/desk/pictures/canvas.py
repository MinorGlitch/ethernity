"""Terminal canvas with two independently shaded half cells per character."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import lru_cache
from itertools import groupby
from operator import itemgetter
from typing import NamedTuple
from unicodedata import category, normalize

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from textual.color import Color
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget


def letters_of(words: str) -> list[tuple[str, int]]:
    """The words letter by letter, as a canvas writes them, each with the cells that it takes.

    Accents and other marks are part of the letter before them, also when a name has them on
    their own. What joins several emoji into one is left out: each stands in cells of its own,
    so the words take as much room as is counted here.
    """

    letters: list[tuple[str, int]] = []
    for char in normalize("NFC", words):
        cells = cell_len(char)
        if cells:
            letters.append((char, cells))
        elif letters and _is_mark(char):
            before, cells = letters[-1]
            letters[-1] = before + char, cells
    return letters


def _is_mark(char: str) -> bool:
    """Whether something without a width of its own is drawn on the letter before it."""

    # A variation selector would make some letters wider than the cells that they have here.
    is_selector = "\ufe00" <= char <= "\ufe0f"
    return category(char)[0] in "ML" and not is_selector


class _Letter(NamedTuple):
    """What stands on a cell. The second cell of a wide letter has an empty one."""

    letter: str
    ink: Color
    bold: bool


class Canvas:
    """Half cells with a colour, and letters on top of them."""

    def __init__(self, width: int, height: int, ground: Color) -> None:
        self.halves = [[ground] * width for _ in range(2 * height)]
        self.letters: dict[tuple[int, int], _Letter] = {}
        self.area = Region(0, 0, width, 2 * height)

    def fill(self, region: Region, colour: Color) -> None:
        x, y, width, height = region.intersection(self.area)
        for row in range(y, y + height):
            self.halves[row][x : x + width] = [colour] * width
            self._clear(range(x, x + width), row // 2)

    def colour_at(self, x: int, y: int) -> Color | None:
        """The colour of a half cell. None outside the canvas."""
        return self.halves[y][x] if self.area.contains(x, y) else None

    def tint(self, region: Region, colour: Color, part: float) -> None:
        """Mix this much of the colour into what is there."""
        x, y, width, height = region.intersection(self.area)
        for row in range(y, y + height):
            line = self.halves[row]
            line[x : x + width] = [old.blend(colour, part) for old in line[x : x + width]]

    def shade(self, region: Region, shadow: Color) -> None:
        x, y, width, height = region.intersection(self.area)
        for row in range(y, y + height):
            line = self.halves[row]
            line[x : x + width] = [blend(colour, shadow) for colour in line[x : x + width]]
        for column in range(x, x + width):
            for row in range(y // 2, (y + height) // 2):
                if letter := self.letters.get((column, row)):
                    self.letters[column, row] = letter._replace(ink=blend(letter.ink, shadow))

    def write(self, x: int, y: int, words: str, ink: Color, *, bold: bool = False) -> None:
        """Write on the cells whose upper half is ``y``. A wide letter takes two of them."""
        column = x
        for letter, cells in letters_of(words):
            self._set(column, y, _Letter(letter, ink, bold), cells)
            column += cells

    def _set(self, column: int, y: int, letter: _Letter, cells: int) -> None:
        """Put a letter on its cells. One that would be partly outside is left out."""

        if self.area.contains(column, y) and self.area.contains(column + cells - 1, y):
            row = y // 2
            self._clear(range(column, column + cells), row)
            self.letters[column, row] = letter
            for after in range(column + 1, column + cells):
                self.letters[after, row] = letter._replace(letter="")

    def _clear(self, columns: range, row: int) -> None:
        """Take the letters off these cells. A wide one that is partly on them goes as a whole."""

        if not (self.letters and columns):
            return
        if self._is_second_half(columns.start, row):
            self.letters.pop((columns.start - 1, row), None)
        if self._is_second_half(columns.stop, row):
            self.letters.pop((columns.stop, row), None)
        for column in columns:
            self.letters.pop((column, row), None)

    def _is_second_half(self, column: int, row: int) -> bool:
        letter = self.letters.get((column, row))
        return letter is not None and not letter.letter

    def put(
        self, x: int, y: int, picture: Canvas, *, rows: int, seen: float = 1.0, through: Color
    ) -> None:
        """Lay the first ``rows`` half lines of another canvas here, its corner at ``(x, y)``.

        It covers what is there. ``seen`` is how much of it shows, from 0 to 1. The rest is the
        colour ``through``.
        """

        left, top, width, height = Region(
            x, y, picture.area.width, min(rows, picture.area.height)
        ).intersection(self.area)
        for row in range(top, top + height):
            line = picture.halves[row - y][left - x : left - x + width]
            if seen < 1:
                line = [through.blend(colour, seen) for colour in line]
            self.halves[row][left : left + width] = line
            self._clear(range(left, left + width), row // 2)
        if y % 2:
            return
        for (column, row), letter in picture.letters.items():
            if letter.letter and 2 * row < rows:
                ink = letter.ink if seen >= 1 else through.blend(letter.ink, seen)
                laid = letter._replace(ink=ink)
                self._set(x + column, y + 2 * row, laid, cell_len(letter.letter))

    def lines(self) -> list[CanvasLine]:
        """Everything on the canvas, line by line."""

        written: dict[int, dict[int, _Letter]] = {}
        for (column, row), letter in self.letters.items():
            written.setdefault(row, {})[column] = letter
        halves = zip(self.halves[::2], self.halves[1::2], strict=True)
        return [CanvasLine(*both, written.get(row, {})) for row, both in enumerate(halves)]

    def strips(self) -> tuple[Strip, ...]:
        return tuple(line.strip() for line in self.lines())


class CanvasLine(NamedTuple):
    """One line of a canvas: its two halves, and the letters on it by their columns.

    Two lines that are equal look the same, so a picture that moves can keep the strip of a line
    that did not change.
    """

    upper: Sequence[Color]
    lower: Sequence[Color]
    letters: Mapping[int, _Letter]

    def strip(self) -> Strip:
        cells, letters = zip(self.upper, self.lower, strict=True), self.letters
        segments: list[Segment] = []
        if letters:
            styled = (
                _styled(upper, lower, letters.get(column))
                for column, (upper, lower) in enumerate(cells)
            )
            for style, run in groupby(styled, key=itemgetter(0)):
                segments.append(Segment("".join(letter for _, letter in run), style))
        else:
            # Most lines have no letters, and then only a few colours change along the line.
            for (upper, lower), pairs in groupby(cells):
                style, letter = _styled(upper, lower, None)
                segments.append(Segment(letter * sum(1 for _ in pairs), style))
        return Strip(segments, len(self.upper))


# A picture that moves has the same few cells again in each of its moments.
@lru_cache(maxsize=4096)
def _styled(upper: Color, lower: Color, letter: _Letter | None) -> tuple[Style, str]:
    """How a cell with these two halves is sent to the terminal."""

    if letter is not None:
        ink = letter.ink.rich_color
        return Style(color=ink, bgcolor=upper.rich_color, bold=letter.bold), letter.letter
    if upper == lower:
        return Style(bgcolor=upper.rich_color), " "
    return Style(color=upper.rich_color, bgcolor=lower.rich_color), "▀"


def blend(colour: Color, shadow: Color) -> Color:
    return colour.blend(shadow, shadow.a, 1)


def colours_of(widget: Widget, names: Sequence[str]) -> list[Color]:
    """The colours that the stylesheet gives to these parts of a drawing."""
    return [widget.get_component_styles(name).color for name in names]
