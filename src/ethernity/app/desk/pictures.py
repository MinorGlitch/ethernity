"""The drawings of the desk: the logo, the papers on Home, one page, and the wall of all pages.

They are drawn in half cells, two above each other, because those are about square. A page brings
its own colours with it, as its design prints them. All other colours come from the stylesheet.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby, islice, pairwise, product
from math import ceil, floor
from operator import itemgetter
from random import Random
from typing import Literal, NamedTuple, Protocol, TypeAlias, get_args
from unicodedata import category, normalize

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from textual.color import Color, Gradient
from textual.geometry import Region, Size
from textual.reactive import reactive
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from ethernity.app.desk.logo import (
    DEEP,
    FLIGHT,
    LOGO,
    LOGO_CELLS,
    LOGO_WIDTH,
    PLAIN,
    logo_moment,
)
from ethernity.page_sizes import A4_WIDTH_MM
from ethernity.tasks.models import DocumentKind, MarkKind

# What a page is made of. Read-only, so that any type with these facts will do.


class PrintedBand(Protocol):
    """The coloured band at the top of a page."""

    @property
    def fill(self) -> str: ...


class PrintedCode(Protocol):
    """Where a code stands, as parts of the width and height of the page."""

    @property
    def x(self) -> float: ...
    @property
    def y(self) -> float: ...
    @property
    def width(self) -> float: ...
    @property
    def height(self) -> float: ...


class PrintedMark(Protocol):
    """Something that is printed on a page, as parts of its width and height.

    A "fill" is a painted box, a "frame" the line around one, "words" a place with text: ``line``
    is how high one line of it is.
    """

    @property
    def kind(self) -> MarkKind: ...
    @property
    def x(self) -> float: ...
    @property
    def y(self) -> float: ...
    @property
    def width(self) -> float: ...
    @property
    def height(self) -> float: ...
    @property
    def colour(self) -> str: ...
    @property
    def line(self) -> float: ...


class PrintedPage(Protocol):
    """What one page looks like. It must be hashable. None means that the theme decides.

    ``marks`` are what the design prints on it besides the title and the codes, in the order in
    which it prints them. A page without them is drawn as a plain one. ``title_at`` is where the
    title starts on a page with marks, as parts of the width and height.
    """

    @property
    def width_mm(self) -> float: ...
    @property
    def height_mm(self) -> float: ...
    @property
    def paper(self) -> str | None: ...
    @property
    def ink(self) -> str | None: ...
    @property
    def title(self) -> str: ...
    @property
    def title_at(self) -> tuple[float, float]: ...
    @property
    def subtitle_ink(self) -> str | None: ...
    @property
    def band(self) -> PrintedBand | None: ...
    @property
    def rule(self) -> str | None: ...
    @property
    def codes(self) -> tuple[PrintedCode, ...]: ...
    @property
    def marks(self) -> tuple[PrintedMark, ...]: ...


@dataclass(frozen=True, slots=True)
class Paper:
    """One paper of a fan. ``name`` stands on it when it is too narrow for its title."""

    page: PrintedPage
    name: str


Arrangement: TypeAlias = Literal["backup", "restore", "add_files", "replace", "rebuild", "kit"]


@dataclass(frozen=True, slots=True)
class Fan:
    """Papers, and how they lie. The arrangement says which place the first one has, and so on."""

    arrangement: Arrangement
    papers: tuple[Paper, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Document:
    """One PDF: the page of it to show, and how many it has. None while they are not counted.

    ``name`` stands on the page when it is too narrow for its title. ``holds_passphrase`` is True
    when the passphrase is printed on it, so that this paper alone opens the backup.
    """

    kind: DocumentKind
    page: PrintedPage
    name: str
    pages: int | None
    holds_passphrase: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class BlankPapers:
    """The papers of a new backup before anything is printed on them. The large one says its size.

    ``name`` is what the paper is called, ``width`` and ``height`` are its measures in words.
    """

    name: str
    width: str
    height: str
    width_mm: float
    height_mm: float


@dataclass(frozen=True, slots=True)
class SheetRow:
    """A backup, and beside it every one of its sheets. Those after the first ``needed`` are dim."""

    page: Paper
    sheets: tuple[Paper, ...]
    needed: int


# What the first setup shows, one after the other.
SetupPicture: TypeAlias = BlankPapers | Fan | SheetRow


# How the pile of one PDF looks. Before a run and during it:
# - "empty": it is not made yet.
# - "preparing": it is being made now.
# - "checking": it is made, and is being read back now.
# - "inked": what it will look like, or what was made.
# - "checked": it is made and was read back without a fault.
# - "given up": it was checked, but the run is stopping and will not keep it.
# After a run that saved nothing:
# - "failed": the one that the run failed at.
# - "unsaved": it was made, but is not kept.
# - "unmade": the run ended before it was made.
PaperState: TypeAlias = Literal[
    "empty",
    "preparing",
    "checking",
    "inked",
    "checked",
    "given up",
    "failed",
    "unsaved",
    "unmade",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Pile:
    """A document on the wall, with the words below it. The short ones are for a narrow pile."""

    document: Document
    label: str
    short_label: str
    state: PaperState = "inked"


class _Place(NamedTuple):
    """Where a paper lies. All in widths of the largest paper, ``layer`` 0 is the lowest.

    A paper with ``above`` ends that many lines above the foot of the largest paper, and ``y``
    only says about where that is.
    """

    x: float
    y: float
    width: float
    layer: int
    above: int | None = None


# A paper is about as many lines high as this share of its columns.
_LINES = 0.71


def _at_the_foot(x: float, width: float, layer: int, above: int = 0) -> _Place:
    """A smaller paper that ends with the largest one, or a few lines above its foot."""
    return _Place(x, _LINES * (1 - width), width, layer, above)


_PLACES: dict[Arrangement, tuple[_Place, ...]] = {
    # The pages, the guide, two sheets.
    "backup": (
        _Place(0, 0, 1, 3),
        _Place(1.1, 0, 0.46, 0),
        _at_the_foot(1.1, 0.46, 2),
        _at_the_foot(1.2, 0.46, 1, above=1),
    ),
    # The pages, two sheets.
    "restore": (_Place(0, 0, 1, 0), _Place(-0.56, 0, 0.46, 1), _at_the_foot(-0.56, 0.46, 2)),
    # The original, an older update, the new one.
    "add_files": (_Place(-0.56, 0, 0.46, 0), _at_the_foot(-0.56, 0.46, 1), _Place(0, 0, 1, 2)),
    # The first sheet, the second, the third.
    "replace": (_Place(0, 0, 1, 2), _Place(1.1, 0, 1, 1), _Place(2.2, 0, 1, 0)),
    # The new backup, the original, two old updates.
    "rebuild": (
        _Place(0, 0, 1, 3),
        _Place(-0.56, 0, 0.46, 0),
        _at_the_foot(-0.56, 0.46, 1, above=1),
        _at_the_foot(-0.56, 0.46, 2),
    ),
    "kit": (_Place(0, 0, 1, 1), _Place(1.1, 0, 1, 0)),
}

# The papers of the first setup stand where Home has those of a new backup, so that the large page
# never moves. Their middle, across and down.
_SETUP_PLACES = _PLACES["backup"]
_SETUP_MIDDLE = max(place.x + place.width for place in _SETUP_PLACES) / 2
_SETUP_HALFWAY = (
    min(place.y for place in _SETUP_PLACES)
    + max(place.y + place.width * _LINES for place in _SETUP_PLACES)
) / 2
# How far a sheet that may get lost fades into the ground.
_LOSS_FADES = 0.6
# How long print takes to come in from the top.
_PRINT_SECONDS = 0.35

# From this width on the large page is drawn as it is printed, with its whole title. Below it, it
# has only its short name and the simple drawing.
_WIDE = 22
# A smaller paper beside the large one is a sign for its document. It is drawn as it is printed
# only from this width on: below it, its codes would be blots and its boxes pale blocks. Until
# then it has the simple drawing and its short name, however wide it is.
_WIDE_BESIDE = 40
# How much darker a paper gets with each layer that it lies further back.
_DARKER = 0.04
# Codes are drawn larger than printed, or nothing of them could be seen: at most this much, when
# there are several on the page and when there is only one.
_LARGER, _LARGER_ALONE = 1.55, 2.2
# On a small paper all codes take more of its width than this. They come close to each other then,
# and one free dot is not seen between them, because their corners are one apart too.
_CROWDED = 0.3
# From this size on the three corners of a code stand apart.
_CORNERED = 5
# A code this large has loose dots between its corners: this many of its free dots are on. A page
# with more codes than this is calm: its dots are fewer and fainter, or it would be a wall of dots.
_DOTS_FROM, _DOTS_MOST_CODES, _DOTS_ON, _CALM_DOTS_ON = 9, 4, 0.36, 0.26
# From this size on a corner is 5 dots wide, and from this size on a ring of 3.
_LARGE_CORNERS, _RING_CORNERS = 14, 7
# How much of the ink the tile of a code, its loose dots and its corners have.
_TILE, _DOT, _CALM_DOT, _CORNER = 0.1, 0.36, 0.22, 0.62
# A code under a veil has more of the ink in its tile and its dots, or they would not be seen.
_VEILED_TILE, _VEILED_DOT = 0.24, 0.5
# A paper with one code shows lines of text below it from this many columns on.
_ROOM_FOR_LINES = 13
# How much of its colour the rule below the title has on a page that is not drawn as printed.
_SOFT_RULE = 0.4

# A page that is drawn as it is printed. Something smaller than this part of a half cell is not
# seen, and the thinnest thing that is seen still has this much of its colour. A painted box that
# covers a part of its half cells keeps more of its colour than that part: the part to this power.
_SEEN, _FAINTEST, _FADING = 0.8, 0.2, 0.6
# A box of two half cells or less holds one number. It is a dot of this strength, not a square.
_SMALL_BOX = 0.45
# A frame is drawn from this size on, with this much of its colour. Smaller ones would be blots.
_FRAME_FROM, _FRAME_STRENGTH = 10, 0.22
# Text is a bar for each line: this much of the height of the line, and never fainter or stronger
# than this. Larger letters are stronger: by this much for each half cell of their line.
_TEXT_BAR, _FAINT_TEXT, _STRONG_TEXT, _STRONGER_BY_LINE = 0.6, 0.28, 0.8, 0.4
# Rows of codes that are closer than this have no room for the names of the codes between them.
_ROOM_FOR_NAMES = 4
# The card that a design prints behind its codes reaches this far around them at most.
_CARD_MARGIN = 2
# The half cells that the number of a page takes at its bottom: its line, and half a line above.
_NUMBER_LINES = 3
# Something that would differ from the paper by less than this part of the whole range of a
# colour is left out. It would be a pale blot, not a box or a line. What is thinner than small has
# to differ more: twice as much at half the size.
_TOLD_APART = 0.05
# What is printed around one code belongs to it when it is at most this many times as large as the
# code. Printed edges that are closer than this part of a half cell are one edge.
_CARD, _SLACK = 2.6, 0.3
# A row of a list in step is at most this many half cells from its place in the list as it is
# printed. Up to four rows always are: their step is rounded by a half at most, which puts the
# first and the last three quarters out. The list as a whole then stands on the half cell above
# or below where it is printed.
_OUT_OF_STEP = 0.75
# A mark smaller than this many half cells that lies at most this far outside the card of a code
# is one of the ticks at its corners. On a large page they are larger: then both are these parts
# of the side of the code.
_TICK, _HOLD = 1.5, 0.6
_TICK_OF_CODE, _HOLD_OF_CODE = 0.12, 0.06
# Something smaller than this on one side has the size it is printed in. Larger things have their
# edges where they are printed, so that boxes which touch in print touch here too. It is also how
# thick something is from which it counts as a box, and how close "printed near a code" is.
_SMALL = 3


class Look(NamedTuple):
    """The colours that don't belong to a page."""

    ground: Color
    paper: Color
    ink: Color
    shadow: Color


class PassphraseLook(NamedTuple):
    """The colours of the place on a page where the passphrase is printed."""

    ground: Color
    ink: Color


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
            line[x : x + width] = [_blend(colour, shadow) for colour in line[x : x + width]]
        for column in range(x, x + width):
            for row in range(y // 2, (y + height) // 2):
                if letter := self.letters.get((column, row)):
                    self.letters[column, row] = letter._replace(ink=_blend(letter.ink, shadow))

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


def _blend(colour: Color, shadow: Color) -> Color:
    return colour.blend(shadow, shadow.a, 1)


def _shorten(words: str, room: int) -> str:
    """Leave out whole words at the end until the rest fits. Empty when not even one does."""
    if len(words) > room:
        words = words.partition(" | ")[0]
    while words and len(words) > room:
        words = words.rpartition(" ")[0].rstrip(" +-/|")
    return words


@lru_cache(maxsize=16)
def _draw_fan(fan: Fan, width: int, height: int, look: Look) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.ground)
    papers = sorted(
        zip(_PLACES[fan.arrangement], fan.papers, strict=False), key=lambda lying: lying[0].layer
    )
    unit, left, top = _room_for([place for place, _ in papers], width, height)
    for seed, (place, paper) in enumerate(papers):
        page = paper.page
        area = _area_of(place, page.height_mm / page.width_mm, unit, left, top)
        _draw_shadow(canvas, area, look)
        in_front = len(papers) - 1 - seed
        PageDrawing(canvas, area, in_front * _DARKER, look, beside=place.width < 1).draw(
            page, _name_at(place, paper), seed
        )
    return canvas.strips()


def _name_at(place: _Place, paper: Paper) -> str:
    """The short name of a paper. One that only looks out behind another has no room for it."""
    return "" if place.above else paper.name


def _area_of(place: _Place, ratio: float, unit: float, left: float, top: float) -> Region:
    """Where a paper lies on the canvas. ``ratio`` is its height in widths of it."""

    columns = round(place.width * unit)
    rows = _rows_of(columns, ratio)
    if place.above is None:
        # Rounded by itself, so that the papers are as far apart at every place of the first.
        y = 2 * (round(top) + round(place.y * unit))
    else:
        whole = _rows_of(round(unit), ratio)
        looks_out = 2 * place.above
        if looks_out and whole - 2 * rows == looks_out:
            # It would lie against a paper of its size at the head of the largest one. It looks
            # out by a half cell less, and the shadow of that paper falls between them.
            looks_out -= 1
        y = 2 * round(top) + whole - rows - looks_out
    return Region(round(left + place.x * unit), y, columns, rows)


def _draw_shadow(canvas: Canvas, area: Region, look: Look) -> None:
    canvas.shade(Region(area.x + 1, area.y + 1, area.width, area.height), look.shadow)


@lru_cache(maxsize=32)
def _draw_setup(picture: SetupPicture, width: int, height: int, look: Look) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.ground)
    unit, left, top = _room_for(_SETUP_PLACES, width, height)
    # A small paper is drawn small, around the same middle, so that no size of paper stands lower.
    across, down = _paper_of(picture)
    scale = min(1, across / A4_WIDTH_MM)
    left += (1 - scale) * unit * _SETUP_MIDDLE
    top += (1 - scale) * unit * _SETUP_HALFWAY
    unit *= scale

    def lay(place: _Place) -> Region:
        area = _area_of(place, down / across, unit, left, top)
        _draw_shadow(canvas, area, look)
        return area

    match picture:
        case BlankPapers():
            area = Region()
            for place in sorted(_SETUP_PLACES, key=lambda place: place.layer):
                area = lay(place)
                darkness = look.shadow.with_alpha((3 - place.layer) * _DARKER)
                canvas.fill(area, _blend(look.paper, darkness))
            _write_size(canvas, area, picture, look)
        case Fan(papers=papers):
            lying = sorted(
                zip(_SETUP_PLACES, papers, strict=False), key=lambda lying: lying[0].layer
            )
            for seed, (place, paper) in enumerate(lying):
                darker = (len(lying) - 1 - seed) * _DARKER
                name = _name_at(place, paper)
                drawing = PageDrawing(canvas, lay(place), darker, look, beside=place.width < 1)
                drawing.draw(paper.page, name, seed)
        case SheetRow(page=page, sheets=sheets, needed=needed):
            # The numbers make each code look the same as on the question before.
            beside = lay(_SETUP_PLACES[0])
            PageDrawing(canvas, beside, 0, look).draw(page.page, page.name, 3)
            ratio = down / across
            shorter = _rows_of(round(unit), ratio) - _rows_of(round(_SHEET_WIDTH * unit), ratio)
            places = _sheet_places(len(sheets), shorter // 2, beside.y // 2)
            for number, (place, sheet) in enumerate(zip(places, sheets, strict=True), 1):
                area = lay(place)
                drawing = PageDrawing(canvas, area, 0, look, beside=True)
                drawing.draw(sheet.page, sheet.name, number)
                if number > needed:
                    canvas.shade(area, look.ground.with_alpha(_LOSS_FADES))
    return canvas.strips()


def _paper_of(picture: SetupPicture) -> tuple[float, float]:
    match picture:
        case BlankPapers(width_mm=width, height_mm=height):
            return width, height
        case Fan(papers=(paper, *_)) | SheetRow(page=paper):
            return paper.page.width_mm, paper.page.height_mm
    raise ValueError("there is no paper to draw")


# The sheets of the last question: how wide one is, and where the first one begins. The head of
# a sheet, with its name and the rule below it, takes this many lines.
_SHEET_WIDTH, _SHEETS_FROM, _HEAD_LINES = 0.5, 1.08, 3


def _sheet_places(count: int, lines: int, above: int) -> list[_Place]:
    """Lay the sheets over each other so that the head of each one can be read.

    They take the room that the papers of the other questions take: from the top of the page
    beside them down to its foot, and as far to the right. ``lines`` is how many lines a sheet is
    shorter than that page. When these are too few for the head of each sheet, the first sheets
    start above the page, where ``above`` lines are free. So many sheets that even these are too
    few show less of each head.
    """

    steps = max(count - 1, 1)
    right = max(place.x + place.width for place in _SETUP_PLACES) - _SHEET_WIDTH
    across = (right - _SHEETS_FROM) / steps
    down = max(min(_HEAD_LINES, (lines + above) / steps), lines / steps)
    return [
        _at_the_foot(
            _SHEETS_FROM + across * place,
            _SHEET_WIDTH,
            place + 1,
            round(down * (steps - place)),
        )
        for place in range(count)
    ]


def _write_size(canvas: Canvas, area: Region, paper: BlankPapers, look: Look) -> None:
    """Write the name of the paper on it, and beside two of its edges how long they are."""

    words, line = look.paper.blend(look.ink, 0.6), look.paper.blend(look.ink, 0.25)
    # All of these are the upper halves of cells.
    top, foot = area.y + 2, area.bottom - 4
    middle = (top + foot) // 4 * 2

    # Where the title of the document gets printed next.
    canvas.write(area.x + 2, top, paper.name, look.ink, bold=True)
    canvas.write(area.x + 2, foot, "─" * (area.width - 4), line)
    across = f" {paper.width} "
    canvas.write(area.x + (area.width - len(across)) // 2, foot, across, words)
    for row in range(top + 4, foot - 2, 2):
        if abs(row - middle) > 2:
            canvas.write(area.x + 2, row, "│", line)
    canvas.write(area.x + 2, middle, paper.height, words)


def _room_for(places: Sequence[_Place], width: int, height: int) -> tuple[float, float, float]:
    """The width of the largest paper, and where its corner is, so that all of them are in view.

    Two columns and a line stay free on each side, which is room for the shadow too.
    """
    left, top = min(place.x for place in places), min(place.y for place in places)
    across = max(place.x + place.width for place in places) - left
    down = max(place.y + place.width * _LINES for place in places) - top
    unit = max(0, int(min((width - 5) / across, (height - 4) / down, height)))
    return (
        unit,
        (width - 1 - across * unit) / 2 - left * unit,
        (height - down * unit) / 2 - top * unit,
    )


class PageDrawing:
    """Draws one page into its place on the canvas."""

    def __init__(
        self,
        canvas: Canvas,
        area: Region,
        darker: float,
        look: Look,
        *,
        beside: bool = False,
        under_veil: bool = False,
    ) -> None:
        self.canvas = canvas
        self.area = area
        self.look = look
        self.darkness = look.shadow.with_alpha(darker)
        self.wide = area.width >= _WIDE
        self.printed = area.width >= (_WIDE_BESIDE if beside else _WIDE)
        self.margin = 2 if self.wide else 1
        # Whether a veil will lie over the page. Then its codes are drawn stronger.
        self.under_veil = under_veil
        # Where the codes of the last page that was drawn are on the canvas, in their order.
        self.code_places: tuple[Region, ...] = ()

    def draw(
        self,
        page: PrintedPage,
        name: str,
        seed: int,
        *,
        kind: DocumentKind | None = None,
        number: Sequence[str] = (),
        passphrase: PassphraseLook | None = None,
        full: PrintedPage | None = None,
    ) -> None:
        """Draw it. ``number`` has the words for its last line: the first that fit are shown.

        ``passphrase`` has the colours of the place where the passphrase is printed, if it is.
        ``full`` is the same page with all codes that it has room for. A page with its print then
        has each of its codes exactly where that one has it.
        """

        paper = self._colour(page.paper, self.look.paper)
        ink = self._colour(page.ink, self.look.ink)
        number_ink = paper.blend(self._ink_of_subtitle(page), 0.7)
        self.canvas.fill(self.area, paper)
        if not (page.marks and self.printed):
            end = self.area.height - 1
            if self._draw_number(number, number_ink):
                end -= 1
            self._draw_simple(page, name, seed, end, kind=kind, passphrase=passphrase)
            return
        # What is printed at the bottom gives way to the number, and the codes stay above it.
        numbered = bool(self._number_that_fits(number))
        end = self.area.height - (_NUMBER_LINES if numbered else 0)
        self._draw_printed(page, paper, ink, seed, end, full or page)
        self._draw_number(number, number_ink, clears=paper)
        if passphrase is not None:
            self._draw_passphrase(self.area.height - 2, passphrase)

    def _draw_simple(
        self,
        page: PrintedPage,
        name: str,
        seed: int,
        end: int,
        *,
        kind: DocumentKind | None,
        passphrase: PassphraseLook | None,
    ) -> None:
        """Draw a page that is too narrow to show its print, or of which no print is known.

        That is its name, then lines for text, rows for a table, or its codes, as large as they
        can be. It ends above the half cell ``end``.
        """

        paper = self._colour(page.paper, self.look.paper)
        ink = self._colour(page.ink, self.look.ink)
        # Grey is for what can't be read at this size. Ink that is thinner looks lighter.
        grey, light_grey = paper.blend(ink, 0.4), paper.blend(ink, 0.2)
        top = self._draw_head(page, name, paper, ink)
        if kind == "inventory":
            self._draw_table(top, end, grey, light_grey)
            return
        if passphrase is not None:
            end = self._draw_passphrase(end, passphrase)
        if not page.codes:
            self._draw_text(top, end, grey)
            return
        # The bottom keeps free lines for the last words of the page. A paper that is too narrow
        # for them gives the room to its code, which would be a blot.
        crowded = len(page.codes) > 1 or self.area.width < _ROOM_FOR_LINES
        free = 1 if crowded and not self.wide else 4
        body = Region(
            self.margin,
            top,
            max(1, self.area.width - 2 * self.margin),
            max(1, min(self.area.height - free, end) - top),
        )
        squares = _code_squares(page.codes, self.area.size, body)
        self._draw_codes(squares, paper, ink, seed)
        self._draw_notes_beside(squares[0], grey)
        below = max(square.bottom for square in squares) + 1
        if len(squares) == 1:
            for y in islice(range(below, end, 2), 3):
                self._line(self.margin, y, self.area.width - 2 * self.margin, grey)
        elif below <= self.area.height - 3:
            last = self.area.height - 3
            self._line(self.margin, last, self.area.width - 2 * self.margin, light_grey)

    def _draw_printed(
        self,
        page: PrintedPage,
        paper: Color,
        ink: Color,
        seed: int,
        end: int,
        full: PrintedPage,
    ) -> None:
        """Draw what the design prints, where it prints it. Codes end above ``end``."""

        width, height = self.area.width, self.area.height
        title, title_area = self._title_of(page)
        around = _AroundCodes(page, self.area.size)
        if full.codes == page.codes:
            codes = _place_codes(page.codes, self.area.size, title_area, end, around)
        else:
            around_all = _AroundCodes(full, self.area.size)
            codes = _place_codes(full.codes, self.area.size, title_area, end, around_all)
            codes = codes.of(page.codes, full.codes)
        marks = _Marks(self.canvas, self.area, title_area, paper, 1 - self.darkness.a)
        lists = _lists_in_step(page.marks, self.area.size, codes.hide)
        # Words come last, so that a box which is listed after its words is there before them.
        numbered = sorted(enumerate(page.marks), key=lambda numbered: numbered[1].kind == "words")
        for index, mark in numbered:
            region = around.region_of(mark, codes.tiles)
            if region is None:
                region = lists.get(index) or _region_of(mark, width, height)
                region = around.clear_of_codes(mark, region, codes.tiles)
            region = _clear_of_title(mark.kind, region, title_area, mark.y < page.title_at[1])
            if region is not None and region.area and not codes.hide(mark.kind, region):
                marks.draw(mark, region, self._colour(mark.colour, self.look.ink))
        self._draw_codes(codes.tiles, paper, ink, seed)
        self._write(title_area.x, title_area.y, title, ink, bold=True)

    def _title_of(self, page: PrintedPage) -> tuple[str, Region]:
        """The title as it fits, and the cells it takes where the design prints it."""

        width, height = self.area.width, self.area.height
        title = _shorten(page.title, width - self.margin - 1)
        x = max(1, min(round(page.title_at[0] * width), width - len(title) - 1))
        # Letters stand on whole cells. A band keeps its cell.
        row = max(0 if page.band is None else 2, 2 * round(page.title_at[1] * height / 2))
        return title, Region(x, row, len(title), 2)

    def _draw_codes(self, places: Sequence[Region], paper: Color, ink: Color, seed: int) -> None:
        calm = len(places) > _DOTS_MOST_CODES
        self.code_places = tuple(place.translate(self.area.offset) for place in places)
        for index, square in enumerate(self.code_places):
            _draw_code(
                self.canvas, square, paper, ink, 7 * seed + index, calm=calm, veiled=self.under_veil
            )

    def _colour(self, own: str | None, usual: Color) -> Color:
        return _blend(usual if own is None else Color.parse(own), self.darkness)

    def _line(self, x: int, y: int, width: int, colour: Color) -> None:
        self.canvas.fill(Region(self.area.x + x, self.area.y + y, width, 1), colour)

    def _write(self, x: int, y: int, words: str, ink: Color, *, bold: bool = False) -> None:
        self.canvas.write(self.area.x + x, self.area.y + y, words, ink, bold=bold)

    def _draw_head(self, page: PrintedPage, name: str, paper: Color, ink: Color) -> int:
        """Draw the band, the name and the rule. Returns where the rest of the page starts."""

        # The name of a narrow paper may reach its edge: better than no name.
        room = self.area.width - self.margin - (1 if self.wide else 0)
        if page.band is not None:
            fill = self._colour(page.band.fill, self.look.paper)
            self.canvas.fill(Region(*self.area.offset, self.area.width, 2), fill)

        title = _shorten(page.title if self.printed else name, room)
        self._write(self.margin, 2, title, ink, bold=True)
        below = 4
        if page.rule is not None:
            rule = self._colour(page.rule, self.look.ink)
            self._line(0, below, self.area.width, paper.blend(rule, _SOFT_RULE))
        return below + 2

    def _ink_of_subtitle(self, page: PrintedPage) -> Color:
        return self._colour(page.subtitle_ink or page.ink, self.look.ink)

    def _draw_number(
        self, wordings: Sequence[str], ink: Color, *, clears: Color | None = None
    ) -> bool:
        """Write the first words that fit. ``clears`` is the paper, when the line is not free."""

        words = self._number_that_fits(wordings)
        x = self.area.width - self.margin - len(words)
        if words and clears is not None:
            last = Region(
                self.area.x, self.area.bottom - _NUMBER_LINES, self.area.width, _NUMBER_LINES
            )
            self.canvas.fill(last, clears)
        self._write(x, self.area.height - 2, words, ink)
        return bool(words)

    def _number_that_fits(self, wordings: Sequence[str]) -> str:
        room = self.area.width - 2 * self.margin
        return next((words for words in wordings if len(words) <= room), "")

    def _draw_text(self, top: int, end: int, grey: Color) -> None:
        room = self.area.width - 2 * self.margin
        for y in range(top, end, 2):
            self._line(self.margin, y, room, grey)

    def _draw_passphrase(self, end: int, look: PassphraseLook) -> int:
        """Draw the place of the passphrase at the bottom. Returns where it starts.

        The words stand for it. What is on it is never drawn.
        """

        height = 8 if self.wide else 4
        top = (end - height) // 2 * 2
        room = self.area.width - 2 * self.margin
        place = Region(self.area.x + self.margin, self.area.y + top, room, height)
        self.canvas.fill(place, look.ground)
        if self.wide:
            self._write(self.margin + 1, top, "PASSPHRASE", look.ink, bold=True)
            for y in range(top + 2, top + height, 2):
                self._line(self.margin + 1, y, room - 2, look.ink)
        return top - 1

    def _draw_table(self, top: int, end: int, grey: Color, light_grey: Color) -> None:
        """Draw rows that start with the number of a document."""

        x = self.margin + 3
        for y in range(top, end, 3):
            self._line(self.margin, y, 2, grey)
            self._line(x, y, self.area.width - self.margin - x, light_grey)

    def _draw_notes_beside(self, code: Region, grey: Color) -> None:
        """Draw the instructions that are printed to the left of a large code."""

        room = code.x - self.margin - (2 if self.wide else 1)
        if room < 3:
            return
        dots = room >= 7
        x, room, pitch = (self.margin + 2, room - 2, 6) if dots else (self.margin, room, 3)
        for y in islice(range(code.y, code.bottom - 2, pitch), 3):
            self._line(x, y, room, grey)
            if dots:
                self._line(x, y + 2, room - 2, grey)
                self._line(self.margin, y, 1, grey)
                self._line(self.margin, y + 1, 1, grey)


class _Marks:
    """Draws what a design prints on a page. The thinner something is printed, the lighter."""

    def __init__(
        self, canvas: Canvas, area: Region, title: Region, paper: Color, light: float = 1.0
    ) -> None:
        self.canvas = canvas
        self.area = area
        self.title = _around(title)
        self.paper = paper
        # How much of its colours a paper in the shade of another one keeps.
        self.light = light
        # The half cells with a line of text, of a frame or with a small box, so that the next
        # ones stay off them.
        self.written: set[tuple[int, int]] = set()
        self.framed: set[tuple[int, int]] = set()
        self.boxed: set[tuple[int, int]] = set()
        # The half cells of the stripes down the edge of a box.
        self.striped: set[tuple[int, int]] = set()
        # The boxes that are too pale to be seen.
        self.unseen: list[Region] = []
        # The half cells with a line from edge to edge of the paper, and where each is printed.
        self.across: dict[int, float] = {}

    def draw(self, mark: PrintedMark, region: Region, colour: Color) -> None:
        """Draw it into ``region``, which is in half cells of the page."""

        wide, high = mark.width * self.area.width, mark.height * self.area.height
        match mark.kind:
            case "fill":
                self._fill(region, colour, wide, high)
                if region.height == 1 and region.width >= self.area.width:
                    self.across[region.y] = mark.y * self.area.height
            case "frame":
                self._frame(region, colour)
            case "words":
                if wide >= _SEEN:
                    self._draw_lines(region, colour, mark.line * self.area.height, mark.y)

    def _fill(self, region: Region, colour: Color, wide: float, high: float) -> None:
        if max(wide, high) < _SEEN:
            return
        # The stripe down the edge of a box that is not seen is left out with its box.
        is_stripe = wide < _SEEN and region.height > region.width
        if is_stripe and any(box.contains_region(region) for box in self.unseen):
            return
        covered = min(1.0, wide / region.width) * min(1.0, high / region.height)
        strength = max(_FAINTEST, covered**_FADING)
        if max(region.width, region.height) <= 2:
            strength = min(strength, _SMALL_BOX)
        if not self._is_seen(region, colour, strength):
            self.unseen.append(region)
            return
        self._tint(region, colour, strength)
        # A line of a frame under this box is no longer there, and may be drawn again.
        self.framed -= _cells_of(region)
        if max(region.size) <= 2:
            self.boxed |= _cells_of(region)
        elif region.width <= 2:
            self.striped |= _cells_of(region)

    def _is_seen(self, region: Region, colour: Color, strength: float) -> bool:
        """Tell whether it differs enough from the paper.

        A box in the colour of the paper is seen as well when it lies on something else. A thin
        one is not: it would wipe out a line that only rounding has put under it. A box counts
        with its whole colour, so that it does not come and go with how its edges are rounded.
        """

        thick = min(region.size)
        if thick >= _SMALL:
            strength = 1.0
        if self._shows(colour, strength, [self.paper], thick):
            return True
        return thick >= _SMALL and self._shows(colour, strength, self._under(region), thick)

    def _shows(self, colour: Color, strength: float, grounds: Sequence[Color], thick: int) -> bool:
        # A paper in the shade shows what the same paper shows in the light.
        return _shows(colour, strength / self.light, grounds, thick)

    def _under(self, region: Region) -> list[Color]:
        """The colours that lie at a few places of a region now."""

        x, y, width, height = region.translate(self.area.offset)
        quarters = (1, 2, 3)
        places = {
            (x + width * right // 4, y + height * down // 4)
            for right, down in product(quarters, quarters)
        }
        colours = [self.canvas.colour_at(*place) for place in sorted(places)]
        return [colour for colour in colours if colour is not None] or [self.paper]

    def _frame(self, region: Region, colour: Color) -> None:
        if min(region.width, region.height) < _FRAME_FROM:
            return
        under = self._under(Region(region.x, region.y, region.width, 1))
        # A frame on something lighter than the paper is drawn as on the paper. Mixed into the
        # lighter colour, it would be the colour of the paper beside it.
        on_lighter = all(sum(here.rgb) > sum(self.paper.rgb) for here in under)
        # A frame counts as a box, not as a thin line: it is long and closed, and seen sooner.
        if not self._shows(colour, _FRAME_STRENGTH, [self.paper], _SMALL):
            return
        x, y, width, height = region
        across = (Region(x, y, width, 1), Region(x, region.bottom - 1, width, 1))
        down = (Region(x, y, 1, height), Region(region.right - 1, y, 1, height))
        for edges, left, above in ((across, 0, 1), (down, 1, 0)):
            for edge in edges:
                cells = _cells_of(edge)
                # Boxes that touch print one line between them, not two. On either side, or a
                # frame in a frame would keep two of its lines, and no line is drawn twice.
                beside = {
                    (column + way * left, row + way * above)
                    for column, row in cells
                    for way in (-1, 0, 1)
                }
                if 2 * len(beside & self.framed) <= len(cells):
                    self.framed |= cells
                    for part in _outside(edge, self.title):
                        self._draw_edge(part, colour, on_lighter)

    def _draw_edge(self, edge: Region, colour: Color, on_lighter: bool) -> None:
        if on_lighter:
            place = edge.translate(self.area.offset).intersection(self.area)
            self.canvas.fill(place, self.paper.blend(colour, _FRAME_STRENGTH))
        else:
            self._tint(edge, colour, _FRAME_STRENGTH)

    def _draw_lines(self, region: Region, colour: Color, line: float, top: float) -> None:
        """Draw a bar for each line of text that has a free half cell above and below it.

        Free of other text, and of the small boxes that a list has before its rows. ``top`` is
        where the text is printed, in heights of the page.
        """

        thick = max(1, round(line * _TEXT_BAR))
        strength = min(_STRONG_TEXT, max(_FAINT_TEXT, _FAINTEST + _STRONGER_BY_LINE * line))
        for printed in _lines_of(region, line):
            row = self._off_the_line(printed, top * self.area.height + printed - region.y)
            near = _cells_of(Region(region.x, row - 1, region.width, 3))
            in_title = row != printed and Region(region.x, row, region.width, 1).overlaps(
                self.title
            )
            # A line on the small box of a list, or right above it, is its heading with no room
            # left: the row of the list is drawn instead. Text below a small box stays.
            on_box = _cells_of(Region(region.x, row, region.width, 2)) & self.boxed
            # The last half cell of the paper is its edge.
            if near & self.written or on_box or row >= self.area.height - 1 or in_title:
                continue
            # A small box or a stripe before the line keeps a free half cell after it, and so
            # does a stripe that the line starts on. The line starts later for that, and is
            # shorter only while two half cells of it are left.
            later = int((region.x, row) in self.striped)
            before = (region.x + later - 1, row)
            later += int(region.width > 1 and before in self.boxed | self.striped)
            wide = max(min(region.width, 2), region.width - later)
            bar = Region(region.x + later, row, wide, thick)
            self.written |= _cells_of(bar)
            self._tint(bar, colour, strength)

    def _off_the_line(self, row: int, printed: float) -> int:
        """The half cell for a line of text that rounding has put on a line across the paper.

        The one on the side of that line where the text is printed.
        """
        if row not in self.across:
            return row
        return row + 1 if printed >= self.across[row] else row - 1

    def _tint(self, region: Region, colour: Color, strength: float) -> None:
        self.canvas.tint(
            region.translate(self.area.offset).intersection(self.area), colour, strength
        )


def _shows(colour: Color, strength: float, grounds: Sequence[Color], thick: int) -> bool:
    """Tell whether this much of a colour would be seen on most of the colours it is mixed into.

    Something thin has to differ more.
    """

    least = 255 * _TOLD_APART * _SMALL / min(thick, _SMALL)
    seen = sum(strength * _apart(colour, ground) >= least for ground in grounds)
    return 2 * seen > len(grounds)


def _apart(one: Color, other: Color) -> int:
    return max(abs(mine - theirs) for mine, theirs in zip(one.rgb, other.rgb, strict=True))


def _cells_of(region: Region) -> set[tuple[int, int]]:
    return {
        (column, row)
        for column in range(region.x, region.right)
        for row in range(region.y, region.bottom)
    }


def _outside(line: Region, other: Region) -> list[Region]:
    """The parts of a line of one half cell that are not in the other region."""

    if not line.overlaps(other):
        return [line]
    if line.height == 1:
        before = Region(line.x, line.y, other.x - line.x, 1)
        after = Region(other.right, line.y, line.right - other.right, 1)
    else:
        before = Region(line.x, line.y, 1, other.y - line.y)
        after = Region(line.x, other.bottom, 1, line.bottom - other.bottom)
    return [part for part in (before, after) if part.width > 0 and part.height > 0]


def _region_of(mark: PrintedMark, width: int, height: int) -> Region:
    """The half cells of a mark on a page of this size. Even the thinnest has one.

    Each edge is rounded by itself, so that boxes which touch in print touch here too. But a
    small one has the size it is printed in, so that the same boxes are the same everywhere.
    """
    across, down = mark.width * width, mark.height * height
    if max(across, down) < _SMALL and abs(across - down) < _SLACK:
        # A small square stays one.
        across = down = (across + down) / 2
    x, wide = _cells_along(mark.x * width, across)
    y, high = _cells_along(mark.y * height, down)
    return Region(x, y, wide, high)


def _lists_in_step(
    marks: Sequence[PrintedMark], size: tuple[int, int], hidden: Callable[[MarkKind, Region], bool]
) -> dict[int, Region]:
    """Where the marks of short lists are drawn, by their place among the marks.

    Three or more of the same below each other, as far apart each time, are a list. Rounded one
    by one, some of its rows would be further apart or higher than others. So they get one step
    and one height, and the text in a row moves with it. A list so long that a row would then be
    too far from where it is printed stays as it is. So does a list whose text would come to lie
    against other text or among the codes, which would hide a line: boxes never go without the
    text in their rows, or a box would stand a half cell above or below its text. ``hidden``
    tells what is left out among the codes.
    """

    width, height = size
    plain = [_region_of(mark, width, height) for mark in marks]
    moved: dict[int, Region] = {}
    in_rows: set[int] = set()
    left: set[int] = set()

    def way_for(members: Sequence[int], text: Mapping[int, int]) -> dict[int, Region]:
        drawn = [moved.get(index, place) for index, place in enumerate(plain)]
        ways = _in_step(members, text, marks, plain, height)
        return next(
            (
                way
                for way in ways
                if not _is_crowded(way, marks, plain, drawn, height)
                and not _hides_more(way, marks, plain, hidden)
            ),
            {},
        )

    for members in _lists_of(marks):
        if (in_rows | left) & set(members):
            # Text in the rows of a list of boxes goes where its row goes, or stays with it.
            continue
        text = {} if marks[members[0]].kind == "words" else _text_in_rows(members, marks)
        # Text that is in the rows of two lists, one in the other, goes with the first.
        text = {index: row for index, row in text.items() if index not in in_rows}
        if left & text.keys():
            # The frames of boxes that were left where they are printed.
            continue
        way = way_for(members, text)
        moved |= way
        (in_rows if way else left).update(text)
    return moved


def _hides_more(
    stepped: Mapping[int, Region],
    marks: Sequence[PrintedMark],
    plain: Sequence[Region],
    hidden: Callable[[MarkKind, Region], bool],
) -> bool:
    """Tell whether a list in step loses something that is drawn where it is printed."""

    return any(
        hidden(marks[index].kind, place) and not hidden(marks[index].kind, plain[index])
        for index, place in stepped.items()
    )


def _lists_of(marks: Sequence[PrintedMark]) -> list[list[int]]:
    """The marks that may be lists, each from its top down. Those of boxes come first."""

    alike: dict[tuple[MarkKind, str, float, float], list[int]] = {}
    for index, mark in enumerate(marks):
        same = (mark.kind, mark.colour, round(mark.x, 3), round(mark.height, 3))
        alike.setdefault(same, []).append(index)
    lists = [
        sorted(members, key=lambda index: marks[index].y)
        for members in alike.values()
        if len(members) > 2
    ]
    return sorted(lists, key=lambda members: marks[members[0]].kind == "words")


def _text_in_rows(members: Sequence[int], marks: Sequence[PrintedMark]) -> dict[int, int]:
    """The text that is printed in the rows of a list: which mark it is, and the mark of its row.

    A row reaches from where it starts to where the next one starts.
    """

    tops = [marks[index].y for index in members]
    step = (tops[-1] - tops[0]) / (len(tops) - 1)
    rows: dict[int, int] = {}
    for index, mark in enumerate(marks):
        # The middle of its first line, which may start a little above the box of its row.
        middle = mark.y + (min(mark.line, mark.height) or mark.height) / 2
        place = bisect_right(tops, middle) - 1
        if mark.kind == "words" and place >= 0 and middle < tops[place] + step:
            rows[index] = members[place]
    return rows


def _in_step(
    members: Sequence[int],
    text: Mapping[int, int],
    marks: Sequence[PrintedMark],
    plain: Sequence[Region],
    height: int,
) -> Iterator[dict[int, Region]]:
    """The ways to draw the rows of a list and the ``text`` in them in step, the nearest first.

    There is none for a list that is too long or too uneven for it.
    """

    tops = [marks[index].y * height for index in members]
    one = members[0]
    for rows in _rows_in_step(tops, marks[one].height * height, plain[one].height):
        stepped = {
            index: Region(plain[index].x, y, plain[index].width, high)
            for index, (y, high) in zip(members, rows, strict=True)
        }
        for index, row in text.items():
            # As far below the top of its row in every row. Moved by as much as its row, the two
            # roundings would add up and the lines would stand at uneven steps.
            below = _whole((marks[index].y - marks[row].y) * height)
            stepped[index] = plain[index].translate((0, stepped[row].y + below - plain[index].y))
        yield stepped


def _rows_in_step(tops: Sequence[float], high: float, plain: int) -> list[list[tuple[int, int]]]:
    """Where each row of a short list may start, and how high it is: the nearest way first.

    ``tops`` and ``high`` are where the rows are printed, in half cells. ``plain`` is how high
    one is when it is rounded by itself. Every row stays near where it is printed, so there is
    no way for a list that is too long. The others have two: the list starts on the half cell
    above where it is printed or on the one below, for when the nearer one is taken.
    """

    steps = [below - above for above, below in pairwise(tops)]
    if max(steps) - min(steps) >= _SLACK:
        return []
    printed = sum(steps) / len(steps)
    step = _whole(printed)
    if step < 2:
        return []
    if abs(high - printed) < _SLACK:
        # Rows that touch in print.
        high_here = step
    else:
        high_here = plain if high < _SMALL else _whole(high)
    # The whole list is as near to where it is printed as it can be.
    firsts = [top - place * step for place, top in enumerate(tops)]
    middle = sum(firsts) / len(firsts)
    if round(max(abs(first - middle) for first in firsts), 3) > _OUT_OF_STEP:
        return []
    nearest = sorted({floor(middle), ceil(middle)}, key=lambda first: abs(first - middle))
    return [[(first + place * step, high_here) for place in range(len(tops))] for first in nearest]


def _is_crowded(
    stepped: Mapping[int, Region],
    marks: Sequence[PrintedMark],
    plain: Sequence[Region],
    drawn: Sequence[Region],
    height: int,
) -> bool:
    """Tell whether text of a list would come to lie against other text that it was clear of.

    One of the two lines would not be drawn. ``plain`` is where everything is printed, ``drawn``
    where it is drawn so far, with the lists before this one in step.
    """

    now = [stepped.get(index, place) for index, place in enumerate(drawn)]
    words = [index for index, mark in enumerate(marks) if mark.kind == "words"]
    lines = {index: marks[index].line * height for index in words}
    before = _Text({index: _lines_at(plain[index], lines[index]) for index in words})
    after = _Text({index: _lines_at(now[index], lines[index]) for index in words})
    return any(
        after.lie_close(index, other) and not before.lie_close(index, other)
        for index in words
        if index in stepped
        for other in words
        if other != index
    )


@dataclass(frozen=True)
class _Text:
    """The lines of each text of a page, by the place of the text among the marks."""

    lines: Mapping[int, Sequence[Region]]

    def lie_close(self, one: int, other: int) -> bool:
        """Tell whether a line of one text has no free half cell to a line of the other."""

        return any(_next_to(line, here) for line in self.lines[one] for here in self.lines[other])


def _next_to(one: Region, other: Region) -> bool:
    """Tell whether no half cell is free between two things, one of them above the other."""

    return one.grow((1, 0, 1, 0)).overlaps(other)


def _lines_at(place: Region, line: float) -> list[Region]:
    return [Region(place.x, row, place.width, 1) for row in _lines_of(place, line)]


def _lines_of(place: Region, line: float) -> range:
    """The rows where the lines of a text are drawn, a free half cell between two of them.

    As many lines as a place of this height has in print, or as many as have room for all of
    them. More would draw one line that is printed high as two.
    """

    rows = range(place.y, place.bottom, max(2, round(line)))
    printed = round(place.height / line) if line > 0 else len(rows)
    fit = sum(row - place.y + line <= place.height for row in rows)
    return rows[: max(1, printed, fit)]


def _cells_along(start: float, size: float) -> tuple[int, int]:
    first = round(start)
    if size < _SMALL:
        return first, max(1, _whole(size))
    return first, max(1, round(start + size) - first)


def _whole(size: float) -> int:
    """Rounded, and the same for sizes that only differ by how they were worked out."""
    return round(round(size, 3))


class _Box(NamedTuple):
    """Where something is printed, in half cells of the page that are not rounded."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def size(self) -> tuple[float, float]:
        return self.right - self.left, self.bottom - self.top

    def holds(self, other: _Box) -> bool:
        return (
            self.left <= other.left + _SLACK
            and self.top <= other.top + _SLACK
            and other.right <= self.right + _SLACK
            and other.bottom <= self.bottom + _SLACK
        )


def _box_around(boxes: Sequence[_Box]) -> _Box:
    return _Box(
        min(box.left for box in boxes),
        min(box.top for box in boxes),
        max(box.right for box in boxes),
        max(box.bottom for box in boxes),
    )


def _box_of(printed: PrintedMark | PrintedCode, page: tuple[int, int]) -> _Box:
    width, height = page
    left, top = printed.x * width, printed.y * height
    return _Box(left, top, left + printed.width * width, top + printed.height * height)


class _AroundCodes:
    """Places what a design prints around one code: its frame, its card and what is on them.

    A code stands on whole half cells. Rounded by itself, a frame around it would stand loose: a
    half cell to one side at one size of the page, to the other at the next. So all of this keeps
    its distance to the edges of the code, rounded once.
    """

    def __init__(self, page: PrintedPage, size: tuple[int, int]) -> None:
        self.size = size
        self.codes = [_box_of(code, size) for code in page.codes]
        marks = [_box_of(mark, size) for mark in page.marks]
        self.rooms = [self._room_of(code, marks) for code in self.codes]

    def reach(self, codes: Iterable[int]) -> tuple[int, int]:
        """How far these codes are apart at least, across and down, so that this fits between.

        ``codes`` are their places among the codes of the page.
        """

        pairs = [(self.codes[index], self.rooms[index]) for index in codes]
        across = [
            sum(_margins(code.left - room.left, room.right - code.right)) for code, room in pairs
        ]
        down = [
            sum(_margins(code.top - room.top, room.bottom - code.bottom)) for code, room in pairs
        ]
        return max(across, default=0) + 1, max(down, default=0) + 1

    def _room_of(self, code: _Box, marks: Sequence[_Box]) -> _Box:
        """What belongs to the code: the boxes around it alone that are not much larger."""

        wide, high = (side * _CARD for side in code.size)
        cards = [
            mark
            for mark in marks
            if mark.size[0] <= wide
            and mark.size[1] <= high
            and [other for other in self.codes if mark.holds(other)] == [code]
        ]
        room = _box_around([code, *cards])
        # Marks at the corners of a card may be printed a little outside it.
        side = max(code.size)
        hold, tick = max(_HOLD, side * _HOLD_OF_CODE), max(_TICK, side * _TICK_OF_CODE)
        near = _Box(room.left - hold, room.top - hold, room.right + hold, room.bottom + hold)
        ticks = [mark for mark in marks if max(mark.size) < tick and near.holds(mark)]
        return _box_around([room, *ticks]) if cards else room

    def region_of(self, mark: PrintedMark, tiles: Sequence[Region]) -> Region | None:
        """The half cells of a mark that belongs to a code. None when it belongs to none.

        ``tiles`` are the places where the codes are drawn.
        """

        box = _box_of(mark, self.size)
        for code, tile, room in zip(self.codes, tiles, self.rooms, strict=False):
            if room.holds(box):
                across = (code.left, code.right), (tile.x, tile.right)
                down = (code.top, code.bottom), (tile.y, tile.bottom)
                x, right = _held(
                    _beside((box.left, box.right), *across),
                    _beside((room.left, room.right), *across),
                )
                y, bottom = _held(
                    _beside((box.top, box.bottom), *down),
                    _beside((room.top, room.bottom), *down),
                )
                region = Region(x, y, right - x, bottom - y)
                if _is_on_two_sides(region, tile):
                    # A frame has four sides or none: this one lies under the code.
                    return tile
                if mark.kind == "words" and _is_squeezed(box, code, region, tile):
                    # The room of the code has no half cell left between them: no text then.
                    return Region(x, y, 0, 0)
                return region
        return None

    def clear_of_codes(self, mark: PrintedMark, region: Region, tiles: Sequence[Region]) -> Region:
        """Text that is printed clear above or below a code, and would lie against it here.

        It keeps the distance to where the code is drawn, with the frame that belongs to it.
        """

        if mark.kind != "words":
            return region
        box = _box_of(mark, self.size)
        for code, tile, room in zip(self.codes, tiles, self.rooms, strict=False):
            down = (code.top, code.bottom), (tile.y, tile.bottom)
            frame = (room.top, room.bottom), _beside((room.top, room.bottom), *down)
            # The code itself, then the frame around it.
            for printed, drawn in (down, frame):
                gap = max(printed[0] - box.bottom, box.top - printed[1])
                against = Region(tile.x, drawn[0], tile.width, drawn[1] - drawn[0])
                if 0 <= gap < _SMALL and _next_to(region, against):
                    y, bottom = _beside((box.top, box.bottom), printed, drawn)
                    return Region(region.x, y, region.width, bottom - y)
        return region


def _is_on_two_sides(region: Region, tile: Region) -> bool:
    """Tell whether something around a code would reach past it on two opposite sides only.

    By one half cell, which rounding gives to one pair of its sides and not to the other.
    """

    across = (tile.x - region.x, region.right - tile.right)
    down = (tile.y - region.y, region.bottom - tile.bottom)
    return {across, down} == {(0, 0), (1, 1)}


def _is_squeezed(box: _Box, code: _Box, region: Region, tile: Region) -> bool:
    """Tell whether something printed clear above or below a code lies against it when drawn."""

    clear = _whole(max(code.top - box.bottom, box.top - code.bottom)) >= 1
    return clear and _next_to(region, tile)


def _beside(
    mark: tuple[float, float], code: tuple[float, float], tile: tuple[int, int]
) -> tuple[int, int]:
    """Where something starts and ends along one side of a code that is drawn as the tile.

    All three are a start and an end along that side. What reaches over the middle of the code
    keeps the distance of both its ends to the ends of the code. Something else keeps its size
    and the distance of its outer end. When it is printed clear of the code, it is clear of the
    tile too.
    """

    start, end = mark
    before, after = _margins(code[0] - start, end - code[1])
    first, last = tile[0] - before, tile[1] + after
    if start < sum(code) / 2 < end:
        return first, max(last, first + 1)
    size = max(1, _whole(end - start))
    if end <= sum(code) / 2:
        if _whole(code[0] - end) >= 1:
            first = min(first, tile[0] - size - 1)
        return first, first + size
    if _whole(start - code[1]) >= 1:
        last = max(last, tile[1] + size + 1)
    return last - size, last


def _margins(before: float, after: float) -> tuple[int, int]:
    """How far something reaches past the two ends of a code, in whole half cells."""

    if abs(before - after) < _SLACK:
        # As far on both sides in print, so as far on both sides here.
        before = after = (before + after) / 2
    return _whole(before), _whole(after)


def _held(span: tuple[int, int], room: tuple[int, int]) -> tuple[int, int]:
    """A start and an end, moved back into the room they belong to where they stick out."""

    start, end = span
    shift = max(room[0] - start, 0) + min(room[1] - end, 0)
    return start + shift, end + shift


def _around(title: Region) -> Region:
    """The cells of a title, with the one before and the one after it."""
    return title.grow((0, 1, 0, 1))


def _clear_of_title(kind: MarkKind, region: Region, title: Region, above: bool) -> Region | None:
    """Keep the title free. None when the mark is left out for it.

    Text and small boxes that run into the title are left out. A line across it moves to the half
    cell before the title when it is printed ``above`` it, else to the one after it.
    """

    if not region.overlaps(_around(title)):
        return region
    if kind == "words":
        return None
    if kind == "fill" and region.height <= 2:
        row = title.y - 1 if above else title.bottom
        is_line = region.width > title.width
        return Region(region.x, row, region.width, 1) if is_line and row >= 0 else None
    return region


class _PlacedCodes(NamedTuple):
    """Where the codes of a page are drawn.

    ``room`` is what they take together when they stand in rows and columns, with ``gap`` half
    cells between two rows. None when they don't.
    """

    tiles: tuple[Region, ...]
    room: Region | None = None
    gap: int = 0

    def of(self, some: Sequence[PrintedCode], codes: Sequence[PrintedCode]) -> _PlacedCodes:
        """The places of some of these codes only. Each is one that is printed in its place."""

        def distance(one: PrintedCode, other: PrintedCode) -> float:
            return (one.x - other.x) ** 2 + (one.y - other.y) ** 2

        nearest = [
            min(range(len(codes)), key=lambda index: distance(one, codes[index])) for one in some
        ]
        return self._replace(tiles=tuple(self.tiles[index] for index in nearest))

    def hide(self, kind: MarkKind, region: Region) -> bool:
        """Tell whether something printed among the codes would run into them at this size."""

        if self.room is None:
            return False
        if kind != "words":
            if region.height == 1 and region.width >= self.room.width:
                # A line across the page, such as the one over its foot, is no part of a code.
                # It is there while a half cell is free between it and the codes.
                return _next_to(self.room, region)
            # The card of one code, or the box of its name. It lies mostly behind the codes.
            around = self.room.grow((_CARD_MARGIN,) * 4)
            holds = sum(region.contains_region(tile) for tile in self.tiles)
            return holds <= 1 and 2 * region.intersection(around).area >= region.area
        if self.gap < _ROOM_FOR_NAMES:
            # No name fits between two rows, so the first row has none above it either. Nor does
            # the foot of the page touch the last row.
            return region.overlaps(self.room.grow((self.gap, 0, 1, 0)))
        return any(_next_to(tile, region) for tile in self.tiles)


def _place_codes(
    codes: Sequence[PrintedCode],
    page: tuple[int, int],
    title: Region,
    end: int,
    around: _AroundCodes,
) -> _PlacedCodes:
    """Place the codes of a page that is drawn as it is printed, above the half cell ``end``.

    Codes that stand in rows and columns get whole cells between them, the same everywhere, or
    rounding would make some gaps wider than others. They stay below a title that they would run
    into, and come closer to each other when the page is too short for that. Where what is
    printed ``around`` each code is drawn, they keep room for it between them.
    """

    width, height = page
    sizes = [round(code.width, 2) for code in codes]
    if len(set(sizes)) == 1 and len(codes) > 1:
        reach = around.reach(range(len(codes)))
        return _place_together(codes, page, title, end, reach, alone=True)
    # Codes of one size stand together, the others where they are printed.
    tiles: dict[int, Region] = {}
    for size in set(sizes):
        group = [index for index, other in enumerate(sizes) if other == size]
        if len(group) > 1:
            together = _place_together(
                [codes[index] for index in group], page, title, end, around.reach(group)
            )
            tiles.update(zip(group, together.tiles, strict=True))
        else:
            tiles[group[0]] = _true_place(codes[group[0]], width, height, end)
    return _PlacedCodes(tuple(tiles[index] for index in range(len(codes))))


def _place_together(
    codes: Sequence[PrintedCode],
    page: tuple[int, int],
    title: Region,
    end: int,
    reach: tuple[int, int],
    *,
    alone: bool = False,
) -> _PlacedCodes:
    """Place codes of one size, which stand in rows, in columns or in both.

    They keep ``reach`` half cells between them, for what is printed around each. ``alone`` says
    that the page has no codes of another size.
    """

    width, height = page
    # Places that differ by less than rounding are one column or row.
    lefts, tops = [round(code.x, 3) for code in codes], [round(code.y, 3) for code in codes]
    columns, rows = sorted(set(lefts)), sorted(set(tops))
    first = codes[0]
    across, down = _step(columns, width), _step(rows, height)
    # In rows and columns that have the page for themselves, the cards of the codes are left out,
    # and two free half cells are enough.
    free = (2, 2) if alone and min(len(columns), len(rows)) > 1 else reach
    side = max(2, min(round(first.width * width), across - free[0], down - free[1]))
    # The block of them keeps its middle.
    middle_x = (columns[0] + columns[-1] + first.width) / 2 * width
    middle_y = (rows[0] + rows[-1] + first.height) / 2 * height
    wide = (len(columns) - 1) * across + side
    left = round(middle_x - wide / 2)
    below_title = title.bottom if left < title.right and title.x < left + wide else 0
    if len(rows) < 2:
        # One row has no step down that could give way first.
        down = side
    while below_title + (len(rows) - 1) * down + side > end and side > 2:
        down, side = down - 1, side - (0 if down > side + 1 else 1)
    wide, high = (len(columns) - 1) * across + side, (len(rows) - 1) * down + side
    left = round(middle_x - wide / 2)
    top = max(below_title, min(round(middle_y - high / 2), end - high))
    tiles = tuple(
        Region(left + columns.index(x) * across, top + rows.index(y) * down, side, side)
        for x, y in zip(lefts, tops, strict=True)
    )
    if min(len(columns), len(rows)) < 2:
        # One row or one column of them. What is printed around each stays.
        return _PlacedCodes(tiles)
    return _PlacedCodes(tiles, Region(left, top, wide, high), down - side)


def _step(places: Sequence[float], size: int) -> int:
    """How far the codes of two columns or rows are apart: whole half cells, the same for all.

    The whole page when there is one column or row only, which then sets no limit.
    """
    if len(places) < 2:
        return size
    return max(3, round((places[-1] - places[0]) * size / (len(places) - 1)))


def _true_place(code: PrintedCode, width: int, height: int, end: int) -> Region:
    """A square around the middle of the code, of the nearest whole size to the printed one."""

    side = max(2, round(code.width * width))
    x = round((code.x + code.width / 2) * width - side / 2)
    y = round((code.y + code.height / 2) * height - side / 2)
    return Region(x, min(y, max(0, end - side)), side, side)


def _code_squares(
    codes: Sequence[PrintedCode], page: tuple[int, int], body: Region
) -> list[Region]:
    """Make room for the codes of a simple page: around their places, as large as they can be.

    Codes that are printed in one size are drawn in one size. On a page that is too small for all
    of them, some are left out, so that the others don't run into one block.
    """

    width, height = page
    larger = _LARGER if len(codes) > 1 else _LARGER_ALONE

    def square(code: PrintedCode, side: int) -> Region:
        middle_x, middle_y = (code.x + code.width / 2) * width, (code.y + code.height / 2) * height
        around = Region(round(middle_x - side / 2), round(middle_y - side / 2), side, side)
        return around.translate_inside(body)

    sides = dict.fromkeys((code.width for code in codes), 1)
    growing = set(sides)
    while growing:
        for printed in sorted(growing):
            tried = {**sides, printed: sides[printed] + 1}
            squares = [square(code, tried[code.width]) for code in codes]
            if tried[printed] <= printed * width * larger and _have_room(squares, body, width):
                sides = tried
            else:
                growing.remove(printed)
    drawn: list[Region] = []
    for place in _rows_in_one_step([square(code, sides[code.width]) for code in codes], body):
        if all(_are_apart(place, other, 1) for other in drawn):
            drawn.append(place)
    return drawn


def _rows_in_one_step(places: Sequence[Region], body: Region) -> list[Region]:
    """Give the codes of one size in one row one step from each to the next.

    Rounded one by one, codes that are printed as far apart each time have one half cell between
    two of them and two between the next.
    """

    rows: dict[tuple[int, int], list[int]] = {}
    for index, place in enumerate(places):
        rows.setdefault((place.y, place.width), []).append(index)
    stepped = list(places)
    for members in rows.values():
        members.sort(key=lambda index: places[index].x)
        lefts = [places[index].x for index in members]
        steps = [after - before for before, after in pairwise(lefts)]
        if len(members) < 3 or max(steps) - min(steps) != 1:
            continue
        step = round(sum(steps) / len(steps))
        first = round(sum(lefts) / len(lefts) - step * (len(lefts) - 1) / 2)
        first = max(
            body.x, min(first, body.right - step * (len(lefts) - 1) - places[members[0]].width)
        )
        for place, index in enumerate(members):
            stepped[index] = places[index].translate((first + place * step - lefts[place], 0))
    return stepped


def _are_crowded(sides: Sequence[int], page_width: int) -> bool:
    smallest = min(sides)
    return len(sides) > 1 and smallest >= _CORNERED and smallest > _CROWDED * page_width


def _have_room(squares: Sequence[Region], body: Region, page_width: int) -> bool:
    gap = 2 if _are_crowded([square.width for square in squares], page_width) else 1
    apart = all(
        _are_apart(one, other, gap)
        for index, one in enumerate(squares)
        for other in squares[index + 1 :]
    )
    return apart and all(body.contains_region(square) for square in squares)


def _are_apart(one: Region, other: Region, gap: int) -> bool:
    return not one.grow((gap, gap, gap, gap)).overlaps(other)


def _draw_code(
    canvas: Canvas,
    square: Region,
    paper: Color,
    ink: Color,
    seed: int,
    *,
    calm: bool,
    veiled: bool = False,
) -> None:
    """Draw a sign for a code: a light tile with three corners, always the same for one ``seed``.

    A large one has loose dots between the corners, fewer and fainter ones on a ``calm`` page.
    A ``veiled`` one has a darker tile, and also when it is small it has dots between its corners.

    The corners of a real code are 7 dots wide. These never are, so no camera takes it for one.
    """

    side = square.width
    dot = paper.blend(ink, _VEILED_DOT if veiled else _CALM_DOT if calm else _DOT)
    corner_ink = paper.blend(ink, _CORNER)
    dots_on = _CALM_DOTS_ON if calm else _DOTS_ON
    canvas.fill(square, paper.blend(ink, _VEILED_TILE if veiled else _TILE))
    corner = next(
        size
        for least, size in ((_LARGE_CORNERS, 5), (_RING_CORNERS, 3), (_CORNERED, 2), (0, 1))
        if side >= least
    )
    starts = ((0, 0), (side - corner, 0), (0, side - corner))
    dotted = side >= (_CORNERED if veiled else _DOTS_FROM)
    dice = Random(seed)
    for y in range(side):
        for x in range(side):
            is_corner = any(_is_corner_dot(x - left, y - top, corner) for left, top in starts)
            # A corner keeps a free dot around it.
            near = any(
                left - 1 <= x <= left + corner and top - 1 <= y <= top + corner
                for left, top in starts
            )
            # Under a veil the fourth corner is never empty.
            loose = dice.random() < dots_on or (veiled and x == y == side - 2)
            if is_corner:
                canvas.fill(Region(square.x + x, square.y + y, 1, 1), corner_ink)
            elif loose and dotted and not near:
                canvas.fill(Region(square.x + x, square.y + y, 1, 1), dot)


def _is_corner_dot(x: int, y: int, size: int) -> bool:
    """A ring, with a dot in it when it is large enough."""
    if not (0 <= x < size and 0 <= y < size):
        return False
    return {x, y} & {0, size - 1} != set() or 2 <= min(x, y) <= max(x, y) <= size - 3


def colours_of(widget: Widget, names: Sequence[str]) -> list[Color]:
    """The colours that the stylesheet gives to these parts of a drawing."""
    return [widget.get_component_styles(name).color for name in names]


class PageFan(Widget):
    """The papers of a task, as large as there is room for."""

    COMPONENT_CLASSES = {"page-fan--paper", "page-fan--ink", "page-fan--shadow"}
    ALLOW_SELECT = False

    fan: reactive[Fan | None] = reactive(None)

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        look = self._look()
        if self.fan is None or not self.fan.papers or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=look.ground.rich_color))
        return _draw_fan(self.fan, width, height, look)[y]

    def _look(self) -> Look:
        return Look(
            self.background_colors[1],
            *colours_of(self, ("page-fan--paper", "page-fan--ink", "page-fan--shadow")),
        )


class SetupPapers(PageFan):
    """The papers of the first setup. Print comes in from the top, as paper leaves a printer."""

    picture: reactive[SetupPicture | None] = reactive(None)
    # How much of the new picture has come in, from 0 to 1.
    printed: reactive[float] = reactive(1.0)

    def __init__(self) -> None:
        super().__init__()
        self._before: SetupPicture | None = None

    def watch_picture(self, before: SetupPicture | None, picture: SetupPicture | None) -> None:
        if before is None or before == picture:
            return
        # Another size of paper is there at once. Halves of two sizes would look like a mistake.
        self._before = picture if isinstance(picture, BlankPapers) else before
        self.set_reactive(SetupPapers.printed, 0.0)
        self.animate("printed", 1.0, duration=_PRINT_SECONDS, easing="out_cubic")

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        look = self._look()
        picture = self.picture if y < self.printed * height else self._before
        if picture is None or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=look.ground.rich_color))
        return _draw_setup(picture, width, height, look)[y]


# How many pages are drawn behind a page at most, and how many of a longer document make one more.
_MOST_BEHIND, _PAGES_BEHIND = 5, 12


def _sheets_behind(pages: int | None) -> int:
    """Tell how thick the pile is. While nobody has counted the pages it is a plain one."""
    if pages is None:
        return 2
    return min(pages - 1, 1 + pages // _PAGES_BEHIND, _MOST_BEHIND)


def _number_words(number: int, pages: int | None, *, planned: bool) -> tuple[str, ...]:
    if pages is None:
        return ()
    count = f"about {pages}" if planned else str(pages)
    return f"PAGE {number} / {count}", f"{number} / {count}"


@lru_cache(maxsize=16)
def _draw_document(
    document: Document,
    number: int,
    planned: bool,
    width: int,
    height: int,
    look: Look,
    passphrase_look: PassphraseLook,
) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.ground)
    page, pages = document.page, document.pages
    # The room for the pile stays when it gets thinner, so that the page never moves.
    behind = _sheets_behind(pages)
    left = behind if pages is None else min(behind, max(0, pages - number))
    ratio = page.height_mm / page.width_mm
    rows = 2 * height - behind
    columns = min(width - behind, int((rows + 1) / ratio))
    while columns > 0 and _rows_of(columns, ratio) > rows:
        columns -= 1
    if columns <= 0:
        return canvas.strips()
    size = Size(columns, _rows_of(columns, ratio))
    top = (2 * height - size.height - behind) // 4
    area = Region((width - columns - behind) // 2, 2 * top, *size)
    paper = look.paper if page.paper is None else Color.parse(page.paper)
    for sheet in range(left, 0, -1):
        # Every other one is darker, so that each can be seen.
        shade = (0.35 if sheet % 2 else 0.75) + 0.04 * sheet
        canvas.fill(area.translate((sheet, sheet)), paper.blend(look.shadow, shade))
    drawing = PageDrawing(canvas, area, 0, look)
    words = _number_words(number, pages, planned=planned)
    passphrase = passphrase_look if document.holds_passphrase else None
    drawing.draw(page, document.name, 0, kind=document.kind, number=words, passphrase=passphrase)
    return canvas.strips()


def _rows_of(columns: int, ratio: float) -> int:
    """How many half cells a paper is high. It ends with a whole line."""
    return 2 * round(columns * ratio / 2)


class PageView(Widget):
    """One page of a document, as large as there is room for, with the next pages behind it.

    ``number`` says which page it is. ``planned`` is True while the count can still change.
    """

    COMPONENT_CLASSES = {
        "page-view--paper",
        "page-view--ink",
        "page-view--behind",
        "page-view--warning",
        "page-view--warning-ink",
    }
    DEFAULT_CSS = """
    PageView {
        width: 1fr;
        height: 1fr;

        & > .page-view--paper {
            color: $paper;
        }
        & > .page-view--ink {
            color: $paper-ink;
        }
        & > .page-view--behind {
            color: $dim;
        }
        & > .page-view--warning {
            color: $warning;
        }
        & > .page-view--warning-ink {
            color: $ink;
        }
    }
    """
    ALLOW_SELECT = False

    document: reactive[Document | None] = reactive(None)
    number: reactive[int] = reactive(1)
    planned: reactive[bool] = reactive(False)

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        look = Look(
            self.background_colors[1],
            *colours_of(self, ("page-view--paper", "page-view--ink", "page-view--behind")),
        )
        if self.document is None or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=look.ground.rich_color))
        passphrase = colours_of(self, ("page-view--warning", "page-view--warning-ink"))
        lines = _draw_document(
            self.document,
            self.number,
            self.planned,
            width,
            height,
            look,
            PassphraseLook(*passphrase),
        )
        return lines[y]


# The narrowest paper on a wall. When not all of them fit at this size, the wall gets higher.
_NARROWEST = 10
# How much wider than its paper the thickest pile can be, when there is much room and when there
# is little. Much is only taken when the papers get hardly smaller by it.
_THICK, _THIN, _HARDLY = 1.2, 0.45, 0.85
# How many columns are between two piles, and how many empty lines between two rows of them.
_NEAREST, _FARTHEST = 3, 8
_LINES_BETWEEN = 2
# The bar across the pile that is being checked: where it is, as a part of the height of the paper,
# and how much of its colour is on the lines above it, from the bar on.
LIGHT_PLACE, LIGHT_TRAIL = 0.65, (0.4, 0.25, 0.12)
# How far a pile that is not kept has faded.
_FADED: Mapping[PaperState, float] = {"given up": 0.62, "unsaved": 0.8}

_WALL_PARTS = (
    *("paper", "ink", "behind", "empty", "empty-behind", "unchecked", "unchecked-card"),
    *("unread", "given-up", "label", "empty-label", "making-label", "making", "checked"),
    *("failed", "warning", "warning-ink"),
)
_KINDS: tuple[DocumentKind, ...] = get_args(DocumentKind)


class WallLook(NamedTuple):
    """The colours of a wall. ``kinds`` has one for each kind of document, in their order."""

    page: Look
    empty: Color
    empty_behind: Color
    # What lies over a page, and over a small card for one, that nobody has checked yet.
    unchecked: Color
    unchecked_card: Color
    # What paper that waits, and paper that is not kept, fades towards on a light desk. Both are
    # transparent on a dark one, where paper goes towards what is behind it.
    unread: Color
    given_up: Color
    label: Color
    empty_label: Color
    making_label: Color
    making: Color
    checked: Color
    failed: Color
    warning: Color
    warning_ink: Color
    kinds: tuple[Color, ...]

    @property
    def passphrase(self) -> PassphraseLook:
        return PassphraseLook(self.warning, self.warning_ink)

    def of_kind(self, kind: DocumentKind) -> Color:
        return self.kinds[_KINDS.index(kind)]


class _WallSize(NamedTuple):
    """The size of a paper in cells, and how many pages one stripe at the edge of a pile is."""

    columns: int
    lines: int
    pages: int

    def stripes(self, pile: Pile) -> int:
        return ceil(((pile.document.pages or 1) - 1) / self.pages)

    def pile_width(self, pile: Pile) -> int:
        """The paper and its edge, where a cell has two stripes."""
        return self.columns + ceil(self.stripes(pile) / 2)

    def width(self, pile: Pile) -> int:
        return max(self.pile_width(pile), len(_label_words(pile, pile.short_label)))

    def height(self, rows: Sequence[Sequence[Pile]]) -> int:
        """The lines that these rows need at least, each with a line of labels."""
        return max(0, len(rows) * (self.lines + 2) - 1)


def _label_words(pile: Pile, label: str) -> str:
    """The words below a pile, with the least room between them."""
    return " ".join(("■", label, *_page_words(pile)))


def _page_words(pile: Pile) -> tuple[str, ...]:
    pages = pile.document.pages
    return (f"{pages} pages",) if pages is not None and pages > 1 else ()


def _in_rows(piles: Sequence[Pile], size: _WallSize, width: int) -> list[list[Pile]]:
    rows: list[list[Pile]] = []
    free = 0
    for pile in piles:
        needed = size.width(pile) + _NEAREST
        if not rows or needed > free:
            rows.append([])
            free = width + _NEAREST
        rows[-1].append(pile)
        free -= needed
    return rows


def _wall_size(piles: Sequence[Pile], width: int, height: int) -> _WallSize:
    """Find the largest papers with which all piles fit, or the smallest when none do."""

    ratio = max(pile.document.page.height_mm / pile.document.page.width_mm for pile in piles)
    behind = max((pile.document.pages or 1) - 1 for pile in piles)

    def size(columns: int, thickness: float) -> _WallSize:
        stripes = 2 * thickness * columns
        return _WallSize(columns, _rows_of(columns, ratio) // 2, max(1, ceil(behind / stripes)))

    def largest(thickness: float) -> _WallSize:
        for columns in range(width, _NARROWEST, -1):
            tried = size(columns, thickness)
            if (
                all(tried.width(pile) <= width for pile in piles)
                and tried.height(_in_rows(piles, tried, width)) <= height
            ):
                return tried
        return size(_NARROWEST, thickness)

    thick, thin = largest(_THICK), largest(_THIN)
    return thick if thick.columns >= _HARDLY * thin.columns else thin


@lru_cache(maxsize=16)
def _draw_wall(
    piles: tuple[Pile, ...], planned: bool, width: int, height: int, look: WallLook
) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.page.ground)
    # A column on each side is for the mark around a pile.
    room = width - 2
    size = _wall_size(piles, room, height)
    rows = _in_rows(piles, size, room)
    spare = height - size.height(rows)
    between = min(_LINES_BETWEEN, 1 + spare // len(rows))
    gaps = [_gap(row, size, room) for row in rows]
    widest = max(
        sum(map(size.width, row)) + gap * (len(row) - 1)
        for row, gap in zip(rows, gaps, strict=True)
    )
    left = 1 + max(0, room - widest) // 2
    y = max(0, spare - (between - 1) * (len(rows) - 1) + 1) // 2
    seeds = iter(range(len(piles)))
    for row, gap in zip(rows, gaps, strict=True):
        x = left
        for pile in row:
            _PileDrawing(canvas, x, y, size, look).draw(pile, next(seeds), planned=planned)
            x += size.width(pile) + gap
        y += size.lines + 1 + between
    return canvas.strips()


def _gap(row: Sequence[Pile], size: _WallSize, room: int) -> int:
    """How far apart the piles of a row are."""
    if len(row) == 1:
        return _NEAREST
    return min(_FARTHEST, (room - sum(map(size.width, row))) // (len(row) - 1))


class _PileDrawing:
    """Draws one pile and its label into its place on the wall."""

    def __init__(self, canvas: Canvas, x: int, y: int, size: _WallSize, look: WallLook) -> None:
        self.canvas = canvas
        self.x = x
        self.lines = range(2 * y, 2 * (y + size.lines), 2)
        self.area = Region(x, 2 * y, size.columns, 2 * size.lines)
        self.size = size
        self.look = look

    def draw(self, pile: Pile, seed: int, *, planned: bool) -> None:
        look = self.look
        if pile.state in ("empty", "preparing"):
            self.canvas.fill(self.area, look.empty)
            self._draw_edge(pile, look.empty, look.empty_behind, darker=0)
        elif pile.state == "unmade":
            self._draw_outline(pile)
        else:
            self._draw_page(pile, seed, planned)
        if pile.state == "checking":
            self._draw_bar(pile)
        elif pile.state == "failed":
            for x, bar in ((self.x - 1, "▐"), (self.x + self.size.pile_width(pile), "▌")):
                for y in self.lines:
                    self.canvas.write(x, y, bar, look.failed)
        elif pile.state in _FADED:
            towards = look.page.ground + look.given_up
            self.canvas.shade(self._whole(pile), towards.with_alpha(_FADED[pile.state]))
        self._draw_label(pile)

    def _whole(self, pile: Pile) -> Region:
        """The place of the paper together with its edge."""
        return Region(*self.area.offset, self.size.pile_width(pile), self.area.height)

    def _draw_page(self, pile: Pile, seed: int, planned: bool) -> None:
        document, look = pile.document, self.look.page
        drawing = PageDrawing(self.canvas, self.area, 0, look)
        number: tuple[str, ...] = ()
        if drawing.wide:
            # Nobody has to guess whether one page is one.
            unsure = planned and document.pages != 1
            number = _number_words(1, document.pages, planned=unsure)
        drawing.draw(
            document.page,
            document.name,
            seed,
            kind=document.kind,
            number=number,
            passphrase=self.look.passphrase if document.holds_passphrase else None,
        )
        own = document.page.paper
        paper = look.paper if own is None else Color.parse(own)
        self._draw_edge(pile, paper, paper.blend(look.shadow, 0.85))

    def _draw_bar(self, pile: Pile) -> None:
        """Draw a bar with a line in it across the pile, and its light on the lines above."""

        whole, look = self._whole(pile), self.look
        bar = self.lines[int(LIGHT_PLACE * len(self.lines))]
        for above, strength in enumerate(LIGHT_TRAIL, 1):
            line = Region(whole.x, bar - 2 * above, whole.width, 2)
            self.canvas.shade(line.intersection(whole), look.making.with_alpha(strength))
        self.canvas.fill(Region(whole.x, bar, whole.width, 2), look.making)
        self.canvas.write(whole.x, bar, "━" * whole.width, look.making_label)

    def _draw_outline(self, pile: Pile) -> None:
        """Draw where the paper would be, and every other line of the pages behind it."""

        colour, inner = self.look.empty_behind, self.area.width - 2
        self.canvas.write(self.x, self.lines[0], f"╭{'╌' * inner}╮", colour)
        for y in self.lines[1:-1]:
            self.canvas.write(self.x, y, f"╎{' ' * inner}╎", colour)
        self.canvas.write(self.x, self.lines[-1], f"╰{'╌' * inner}╯", colour)
        behind = "▌" * (self.size.pile_width(pile) - self.area.width)
        for y in self.lines[1:-1:2]:
            self.canvas.write(self.area.right, y, behind, colour)

    def _draw_edge(self, pile: Pile, paper: Color, gap: Color, *, darker: float = 0.4) -> None:
        """Draw the pages behind as stripes, by turns light and dark, and darker further back.

        The shadow is lighter than a pile that waits, so that one stays the same to its end.
        """

        stripes = self.size.stripes(pile)
        colours = [
            (gap if stripe % 2 else paper).blend(
                self.look.page.shadow, 0.1 + darker * stripe / stripes
            )
            for stripe in range(stripes)
        ]
        # The last cell can have only one.
        colours += [self.look.page.ground] * (stripes % 2)
        for column in range(len(colours) // 2):
            light, dark = colours[2 * column : 2 * column + 2]
            x = self.area.right + column
            self.canvas.fill(Region(x, self.area.y, 1, self.area.height), dark)
            for y in self.lines:
                self.canvas.write(x, y, "▌", light)

    def _draw_label(self, pile: Pile) -> None:
        look, room = self.look, self.size.width(pile)
        kind = look.kinds[_KINDS.index(pile.document.kind)]
        # The mark, its colour, that of the name, and that of the count.
        mark, mark_ink, name_ink, usual = {
            "empty": ("■", look.empty_label, look.empty_label, look.empty_label),
            "preparing": ("■", kind, look.making_label, look.label),
            "checking": ("■", kind, look.making_label, look.label),
            "inked": ("■", kind, look.label, look.label),
            "checked": ("✓", look.checked, look.label, look.label),
            "given up": ("✓", look.empty_label, look.empty_label, look.empty_label),
            "failed": ("×", look.failed, look.failed, look.label),
            "unsaved": ("■", look.empty_label, look.empty_label, look.empty_label),
            "unmade": ("■", look.empty_label, look.empty_label, look.empty_label),
        }[pile.state]
        if pile.document.holds_passphrase and pile.state in ("inked", "checked"):
            mark, mark_ink = "!", look.warning
        fits = len(_label_words(pile, pile.label)) <= room
        label = pile.label if fits else pile.short_label
        y = self.area.bottom
        self.canvas.write(self.x, y, mark, mark_ink)
        bold = pile.state in ("preparing", "checking", "failed")
        self.canvas.write(self.x + 2, y, label, name_ink, bold=bold)
        for words in _page_words(pile):
            self.canvas.write(self.x + room - len(words), y, words, usual)


class PageWall(Widget):
    """All documents as piles of paper, in the order in which they are given.

    The papers are as large as there is room for. When there are too many, the wall is higher than
    the place it is in, and that one scrolls. Papers that are wide enough say their page number:
    ``planned`` is True while the counts can still change.
    """

    COMPONENT_CLASSES = {
        *(f"page-wall--{part}" for part in _WALL_PARTS),
        *(f"page-wall--{kind}" for kind in _KINDS),
    }
    DEFAULT_CSS = """
    PageWall {
        width: 1fr;
        height: auto;
        padding: 1 0;

        & > .page-wall--paper {
            color: $paper;
        }
        & > .page-wall--ink {
            color: $paper-ink;
        }
        & > .page-wall--behind {
            color: $dim;
        }
        & > .page-wall--empty {
            color: $raised-quiet;
        }
        & > .page-wall--empty-behind {
            color: $line;
        }
        & > .page-wall--unchecked {
            color: $unchecked;
        }
        & > .page-wall--unchecked-card {
            color: $unchecked-card;
        }
        & > .page-wall--unread {
            color: $unread;
        }
        & > .page-wall--given-up {
            color: $given-up;
        }
        & > .page-wall--label {
            color: $muted;
        }
        & > .page-wall--empty-label {
            color: $dim;
        }
        & > .page-wall--making-label {
            color: $foreground;
        }
        & > .page-wall--making {
            color: $accent;
        }
        & > .page-wall--checked {
            color: $success;
        }
        & > .page-wall--failed {
            color: $error;
        }
        & > .page-wall--warning {
            color: $warning;
        }
        & > .page-wall--warning-ink {
            color: $ink;
        }
        & > .page-wall--backup {
            color: $doc-backup;
        }
        & > .page-wall--guide {
            color: $doc-guide;
        }
        & > .page-wall--inventory {
            color: $doc-inventory;
        }
        & > .page-wall--sheet {
            color: $doc-sheet;
        }
        & > .page-wall--signing_sheet, & > .page-wall--kit {
            color: $doc-key;
        }
    }
    """
    ALLOW_SELECT = False

    piles: reactive[tuple[Pile, ...]] = reactive((), layout=True)
    planned: reactive[bool] = reactive(False)

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        if not self.piles:
            return container.height
        size = _wall_size(self.piles, width - 2, container.height)
        return max(container.height, size.height(_in_rows(self.piles, size, width - 2)))

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        ground = self.background_colors[1]
        if not self.piles or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=ground.rich_color))
        return _draw_wall(self.piles, self.planned, width, height, self.wall_look())[y]

    def wall_look(self) -> WallLook:
        """The colours of the wall, as the stylesheet gives them now."""

        ground = self.background_colors[1]
        paper, ink, behind, *others = colours_of(
            self, [f"page-wall--{part}" for part in _WALL_PARTS]
        )
        kinds = colours_of(self, [f"page-wall--{kind}" for kind in _KINDS])
        return WallLook(Look(ground, paper, ink, behind), *others, kinds=tuple(kinds))


# The logo has free room around it: three rows of dots above, two below, and a column on each
# side. The swell is a dot higher than the loop, and the squares fly off to the right and up. Two
# rows of dots make one line.
_LOGO_ABOVE, _LOGO_BELOW = 3, 2
_LOGO_LINES = (_LOGO_ABOVE + len(LOGO) + _LOGO_BELOW) // 2
_LOGO_COLUMNS = LOGO_WIDTH + 2
# One round of the swell, and the moments of it that are drawn.
_LOGO_ROUND = 1.8
_LOGO_FRAMES = 36
_LOGO_STILL = dict.fromkeys(LOGO_CELLS, PLAIN)


class Logo(Widget):
    """The loop that falls apart into squares. While it ``moves``, a swell runs along the loop."""

    COMPONENT_CLASSES = {"logo--start", "logo--end", "logo--deep", "logo--light"}
    ALLOW_SELECT = False

    # The screen says when the logo may move. It has no clock while it may not.
    moves: reactive[bool] = reactive(False)
    # The moment of the round that is drawn. None while the logo stands still.
    frame: reactive[int | None] = reactive(None)

    def __init__(self) -> None:
        super().__init__()
        self._clock: Timer | None = None

    def on_mount(self) -> None:
        pause = not self.moves
        self._clock = self.set_interval(_LOGO_ROUND / _LOGO_FRAMES, self.step_on, pause=pause)

    def watch_moves(self, moves: bool) -> None:
        if self._clock is None:
            return
        if moves:
            self._clock.resume()
        else:
            self._clock.pause()
            self.frame = None

    def step_on(self) -> None:
        """Draw the next moment. Stand still without animations, and while nobody looks."""
        app = self.app
        if not self.moves or app.animation_level == "none" or not app.app_focus:
            self.frame = None
        else:
            self.frame = 0 if self.frame is None else (self.frame + 1) % _LOGO_FRAMES

    def render_line(self, y: int) -> Strip:
        colours = colours_of(self, ("logo--start", "logo--end", "logo--deep", "logo--light"))
        return _logo_line(y, self.size, self.frame, (self.background_colors[1], *colours))


@lru_cache(maxsize=1024)
def _logo_line(y: int, room: Size, frame: int | None, look: tuple[Color, ...]) -> Strip:
    """One line of the logo at one moment. The same lines come again with every round."""
    ground, start, end, deep, light = look
    width, height = room
    # As large as the room allows, in whole steps, so that every dot stays a clean square.
    step = max(1, min(width // _LOGO_COLUMNS, height // _LOGO_LINES))
    # In the middle of the room. A square flies as far as there is room to the right.
    left = (width - step * LOGO_WIDTH) // 2
    flight = max(0, min(FLIGHT, (width - left) // step - LOGO_WIDTH))
    dots = _LOGO_STILL if frame is None else logo_moment(frame / _LOGO_FRAMES, flight)
    rows = [(2 * y + half) // step - _LOGO_ABOVE for half in (0, 1)]
    colours = Gradient((0, start), (1, end))
    last = step * LOGO_WIDTH - 1

    def half(column: int, row: int) -> Color:
        tone = dots.get(((column - left) // step, row))
        if tone is None:
            return ground
        colour = colours.get_color(min(1.0, max(0.0, (column - left) / last)))
        if tone == PLAIN:
            return colour
        return colour.blend(deep, 0.32) if tone == DEEP else colour.blend(light, 0.5)

    def cell(column: int) -> Segment:
        upper, lower = (half(column, row) for row in rows)
        return Segment("\u2580", Style(color=upper.rich_color, bgcolor=lower.rich_color))

    # Cells of one colour become one piece, or a moving logo would send far more than it shows.
    return Strip([cell(column) for column in range(width)], width).simplify()


__all__ = [
    "LIGHT_PLACE",
    "LIGHT_TRAIL",
    "Arrangement",
    "BlankPapers",
    "Canvas",
    "CanvasLine",
    "Document",
    "Fan",
    "Logo",
    "Look",
    "PageDrawing",
    "PageFan",
    "PageView",
    "PageWall",
    "Paper",
    "PaperState",
    "PassphraseLook",
    "Pile",
    "PrintedBand",
    "PrintedCode",
    "PrintedMark",
    "PrintedPage",
    "SetupPapers",
    "SetupPicture",
    "SheetRow",
    "WallLook",
    "colours_of",
    "letters_of",
]
