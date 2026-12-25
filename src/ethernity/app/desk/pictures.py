"""The drawings of the desk: the logo, the papers on Home, one page, and the wall of all pages.

They are drawn in half cells, two above each other, because those are about square. A page brings
its own colours with it, as its design prints them. All other colours come from the stylesheet.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby, islice
from math import ceil
from random import Random
from typing import Literal, NamedTuple, Protocol, TypeAlias, get_args

from rich.segment import Segment
from rich.style import Style
from textual.color import Color, Gradient
from textual.geometry import Region, Size
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from ethernity.page_sizes import A4_WIDTH_MM
from ethernity.tasks.models import DocumentKind

# What a page is made of. Read-only, so that any type with these facts will do.


class PrintedBand(Protocol):
    """The coloured band at the top of a page. ``phrases`` are the parts of its text."""

    @property
    def fill(self) -> str: ...
    @property
    def phrases(self) -> tuple[str, ...]: ...
    @property
    def ink(self) -> str: ...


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


class PrintedPage(Protocol):
    """What one page looks like. It must be hashable. None means that the theme decides."""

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
    def subtitle(self) -> str | None: ...
    @property
    def subtitle_ink(self) -> str | None: ...
    @property
    def band(self) -> PrintedBand | None: ...
    @property
    def rule(self) -> str | None: ...
    @property
    def codes(self) -> tuple[PrintedCode, ...]: ...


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
    """Where a paper lies. All in widths of the largest paper, ``layer`` 0 is the lowest."""

    x: float
    y: float
    width: float
    layer: int


_PLACES: dict[Arrangement, tuple[_Place, ...]] = {
    # The pages, the guide, two sheets.
    "backup": (
        _Place(0, 0, 1, 3),
        _Place(0.87, -0.1, 0.54, 0),
        _Place(1.08, 0.21, 0.5, 1),
        _Place(1.18, 0.43, 0.5, 2),
    ),
    # The pages, two sheets.
    "restore": (_Place(0, 0, 1, 0), _Place(-0.72, 0.26, 0.72, 1), _Place(-0.215, 0.48, 0.72, 2)),
    # The original, an older update, the new one.
    "add_files": (_Place(-0.71, -0.26, 0.7, 0), _Place(-0.385, -0.14, 0.71, 1), _Place(0, 0, 1, 2)),
    # The first sheet, the second, the third.
    "replace": (_Place(0, 0, 1, 2), _Place(0.48, -0.185, 1, 1), _Place(1, -0.39, 1, 0)),
    # The new backup, three old updates.
    "rebuild": (
        _Place(0, 0, 1, 3),
        _Place(-0.685, -0.12, 0.46, 0),
        _Place(-0.61, 0.19, 0.46, 1),
        _Place(-0.54, 0.49, 0.46, 2),
    ),
    "kit": (_Place(0, 0, 1, 1), _Place(0.525, -0.1, 1, 0)),
}

# The papers of the first setup stand where Home has those of a new backup, so that the large page
# never moves. Where the lowest of them ends, and their middle.
_SETUP_PLACES = _PLACES["backup"]
_SETUP_FOOT = max(place.y + place.width * 0.71 for place in _SETUP_PLACES)
_SETUP_MIDDLE = max(place.x + place.width for place in _SETUP_PLACES) / 2
# How far a sheet that may get lost fades into the ground.
_LOSS_FADES = 0.6
# How long print takes to come in from the top.
_PRINT_SECONDS = 0.35

# From this width on a page shows its whole head. Below it, only its short name.
_WIDE = 22
# How much darker a paper gets with each one that lies in front of it.
_DARKER = 0.11
# Codes are drawn larger than printed, or nothing of them could be seen: at most this much, when
# there are several on the page and when there is only one.
_LARGER, _LARGER_ALONE = 1.55, 2.2
# On a small paper all codes take more of its width than this. They come close to each other then,
# and one free dot is not seen between them, because the loose dots inside are one apart too.
_CROWDED = 0.3
# From this size on a code has loose dots, and corners when the page is not crowded.
_DOTTED = 5


class _Look(NamedTuple):
    """The colours that don't belong to a page."""

    ground: Color
    paper: Color
    ink: Color
    shadow: Color


class _Letter(NamedTuple):
    letter: str
    ink: Color
    bold: bool


class _Canvas:
    """Half cells with a colour, and letters on top of them."""

    def __init__(self, width: int, height: int, ground: Color) -> None:
        self.halves = [[ground] * width for _ in range(2 * height)]
        self.letters: dict[tuple[int, int], _Letter] = {}
        self.area = Region(0, 0, width, 2 * height)

    def fill(self, region: Region, colour: Color) -> None:
        x, y, width, height = region.intersection(self.area)
        for row in range(y, y + height):
            self.halves[row][x : x + width] = [colour] * width
            for column in range(x, x + width):
                self.letters.pop((column, row // 2), None)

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
        """Write on the cells whose upper half is ``y``."""
        for column, letter in enumerate(words, x):
            if self.area.contains(column, y):
                self.letters[column, y // 2] = _Letter(letter, ink, bold)

    def strips(self) -> tuple[Strip, ...]:
        return tuple(self._strip(row) for row in range(self.area.height // 2))

    def _strip(self, row: int) -> Strip:
        def cell(column: int) -> tuple[Style, str]:
            upper, lower = self.halves[2 * row][column], self.halves[2 * row + 1][column]
            if letter := self.letters.get((column, row)):
                ink = letter.ink.rich_color
                return Style(color=ink, bgcolor=upper.rich_color, bold=letter.bold), letter.letter
            if upper == lower:
                return Style(bgcolor=upper.rich_color), " "
            return Style(color=upper.rich_color, bgcolor=lower.rich_color), "▀"

        cells = map(cell, range(self.area.width))
        return Strip(
            [
                Segment("".join(letter for _, letter in run), style)
                for style, run in groupby(cells, key=lambda styled: styled[0])
            ],
            self.area.width,
        )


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
def _draw_fan(fan: Fan, width: int, height: int, look: _Look) -> tuple[Strip, ...]:
    canvas = _Canvas(width, height, look.ground)
    papers = sorted(
        zip(_PLACES[fan.arrangement], fan.papers, strict=False), key=lambda lying: lying[0].layer
    )
    unit, left, top = _room_for([place for place, _ in papers], width, height)
    for seed, (place, paper) in enumerate(papers):
        page = paper.page
        area = _area_of(place, page.height_mm / page.width_mm, unit, left, top)
        _draw_shadow(canvas, area, look)
        in_front = len(papers) - 1 - seed
        _PageDrawing(canvas, area, in_front * _DARKER, look).draw(page, paper.name, seed)
    return canvas.strips()


def _area_of(place: _Place, ratio: float, unit: float, left: float, top: float) -> Region:
    """Where a paper lies on the canvas. ``ratio`` is its height in widths of it."""

    columns = round(place.width * unit)
    return Region(
        round(left + place.x * unit),
        2 * round(top + place.y * unit),
        columns,
        _rows_of(columns, ratio),
    )


def _draw_shadow(canvas: _Canvas, area: Region, look: _Look) -> None:
    canvas.shade(Region(area.x - 1, area.y, area.width + 3, area.height + 2), look.shadow)


@lru_cache(maxsize=32)
def _draw_setup(picture: SetupPicture, width: int, height: int, look: _Look) -> tuple[Strip, ...]:
    canvas = _Canvas(width, height, look.ground)
    unit, left, top = _room_for(_SETUP_PLACES, width, height)
    # A small paper is drawn small, in the middle, and stands on the line where the others do.
    across, down = _paper_of(picture)
    scale = min(1, across / A4_WIDTH_MM)
    left += (1 - scale) * unit * _SETUP_MIDDLE
    top += (1 - scale) * unit * _SETUP_FOOT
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
                _PageDrawing(canvas, lay(place), darker, look).draw(paper.page, paper.name, seed)
        case SheetRow(page=page, sheets=sheets, needed=needed):
            # The numbers make each code look the same as on the question before.
            _PageDrawing(canvas, lay(_SETUP_PLACES[0]), 0, look).draw(page.page, page.name, 3)
            places = _sheet_places(len(sheets))
            for number, (place, sheet) in enumerate(zip(places, sheets, strict=True), 1):
                area = lay(place)
                _PageDrawing(canvas, area, 0, look).draw(sheet.page, sheet.name, number)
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


def _sheet_places(count: int) -> list[_Place]:
    """Lay the sheets over each other so that the head of each one can be read."""

    first, last = {1: (0.21, 0.21), 2: (0.08, 0.43), 3: (0.0, 0.44)}.get(count, (-0.1, 0.46))
    steps = max(count - 1, 1)
    return [
        _Place(1.08 + 0.12 / steps * place, first + (last - first) / steps * place, 0.5, place + 1)
        for place in range(count)
    ]


def _write_size(canvas: _Canvas, area: Region, paper: BlankPapers, look: _Look) -> None:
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

    A paper is about as many lines high as 0.71 of its columns. Its shadow needs three columns and
    a line, and one line and column stay free on each side.
    """
    left, top = min(place.x for place in places), min(place.y for place in places)
    across = max(place.x + place.width for place in places) - left
    down = max(place.y + place.width * 0.71 for place in places) - top
    unit = max(0, int(min((width - 5) / across, (height - 4) / down, height)))
    return (
        unit,
        (width - 1 - across * unit) / 2 - left * unit,
        (height - down * unit) / 2 - top * unit,
    )


class _PageDrawing:
    """Draws one page into its place on the canvas."""

    def __init__(self, canvas: _Canvas, area: Region, darker: float, look: _Look) -> None:
        self.canvas = canvas
        self.area = area
        self.look = look
        self.darkness = look.shadow.with_alpha(darker)
        self.wide = area.width >= _WIDE
        self.margin = 2 if self.wide else 1

    def draw(
        self,
        page: PrintedPage,
        name: str,
        seed: int,
        *,
        kind: DocumentKind | None = None,
        number: Sequence[str] = (),
        passphrase: Color | None = None,
    ) -> None:
        """Draw it. ``number`` has the words for its last line: the first that fit are shown.

        ``passphrase`` is the colour of the place where the passphrase is printed, if it is.
        """

        paper = self._colour(page.paper, self.look.paper)
        ink = self._colour(page.ink, self.look.ink)
        # Grey is for what can't be read at this size. Ink that is thinner looks lighter.
        grey, light_grey = paper.blend(ink, 0.4), paper.blend(ink, 0.2)

        self.canvas.fill(self.area, paper)
        top = self._draw_head(page, name, ink)
        end = self.area.height - 1
        if self._draw_number(number, paper.blend(self._ink_of_subtitle(page), 0.7)):
            end -= 1
        if kind == "inventory":
            self._draw_table(top, end, ink, light_grey)
            return
        if passphrase is not None:
            end = self._draw_passphrase(end, passphrase)
        if not page.codes:
            self._draw_text(top, end, grey)
            return
        # The bottom keeps free lines for the last words of the page.
        free = 1 if len(page.codes) > 1 and not self.wide else 4
        body = Region(
            self.margin,
            top,
            max(1, self.area.width - 2 * self.margin),
            max(1, min(self.area.height - free, end) - top),
        )
        squares = _code_squares(page.codes, self.area.size, body)
        crowded = _are_crowded([square.width for square in squares], self.area.width)
        for index, square in enumerate(squares):
            _draw_code(
                self.canvas,
                square.translate(self.area.offset),
                ink,
                7 * seed + index,
                crowded=crowded,
            )
        self._draw_notes_beside(squares[0], ink, grey)
        below = max(square.bottom for square in squares) + 1
        if len(squares) == 1:
            for y in islice(range(below, end, 2), 3):
                self._line(self.margin, y, self.area.width - 2 * self.margin, grey)
        elif below <= self.area.height - 3:
            last = self.area.height - 3
            self._line(self.margin, last, self.area.width - 2 * self.margin, light_grey)

    def _colour(self, own: str | None, usual: Color) -> Color:
        return _blend(usual if own is None else Color.parse(own), self.darkness)

    def _line(self, x: int, y: int, width: int, colour: Color) -> None:
        self.canvas.fill(Region(self.area.x + x, self.area.y + y, width, 1), colour)

    def _write(self, x: int, y: int, words: str, ink: Color, *, bold: bool = False) -> None:
        self.canvas.write(self.area.x + x, self.area.y + y, words, ink, bold=bold)

    def _draw_head(self, page: PrintedPage, name: str, ink: Color) -> int:
        """Draw the band, the names and the rule. Returns where the rest of the page starts."""

        room = self.area.width - self.margin - 1
        if page.band is not None:
            fill = self._colour(page.band.fill, self.look.paper)
            self.canvas.fill(Region(*self.area.offset, self.area.width, 2), fill)
            fitting = [phrase for phrase in page.band.phrases if len(phrase) <= room]
            if self.wide and fitting:
                phrase = max(fitting, key=len)
                x = (self.area.width - len(phrase)) // 2
                self._write(x, 0, phrase, self._colour(page.band.ink, self.look.ink), bold=True)

        title = _shorten(page.title if self.wide else name, room)
        self._write(self.margin, 2, title, ink, bold=True)
        below = 4
        if self.wide and page.subtitle is not None:
            words = _shorten(page.subtitle, room)
            self._write(self.margin, 4, words, self._ink_of_subtitle(page))
            below = 6
        if page.rule is not None:
            self._line(0, below, self.area.width, self._colour(page.rule, self.look.ink))
        return below + 2

    def _ink_of_subtitle(self, page: PrintedPage) -> Color:
        return self._colour(page.subtitle_ink or page.ink, self.look.ink)

    def _draw_number(self, wordings: Sequence[str], ink: Color) -> bool:
        room = self.area.width - 2 * self.margin
        words = next((words for words in wordings if len(words) <= room), "")
        x = self.area.width - self.margin - len(words)
        self._write(x, self.area.height - 2, words, ink)
        return bool(words)

    def _draw_text(self, top: int, end: int, grey: Color) -> None:
        room = self.area.width - 2 * self.margin
        for y in range(top, end, 2):
            self._line(self.margin, y, room, grey)

    def _draw_passphrase(self, end: int, ground: Color) -> int:
        """Draw the place of the passphrase at the bottom. Returns where it starts.

        The words stand for it. What is on it is never drawn.
        """

        height = 8 if self.wide else 4
        top = (end - height) // 2 * 2
        room = self.area.width - 2 * self.margin
        self.canvas.fill(Region(self.area.x + self.margin, self.area.y + top, room, height), ground)
        if self.wide:
            self._write(self.margin + 1, top, "PASSPHRASE", self.look.ink, bold=True)
            for y in range(top + 2, top + height, 2):
                self._line(self.margin + 1, y, room - 2, self.look.ink)
        return top - 1

    def _draw_table(self, top: int, end: int, ink: Color, grey: Color) -> None:
        """Draw rows that start with the number of a document."""

        x = self.margin + 3
        for y in range(top, end, 3):
            self._line(self.margin, y, 2, ink)
            self._line(x, y, self.area.width - self.margin - x, grey)

    def _draw_notes_beside(self, code: Region, ink: Color, grey: Color) -> None:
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
                self._line(self.margin, y, 1, ink)
                self._line(self.margin, y + 1, 1, ink)


def _code_squares(
    codes: Sequence[PrintedCode], page: tuple[int, int], body: Region
) -> list[Region]:
    """Make room for the codes: around where they are printed, and as large as they can be.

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
    for code in codes:
        place = square(code, sides[code.width])
        if all(_are_apart(place, other, 1) for other in drawn):
            drawn.append(place)
    return drawn


def _are_crowded(sides: Sequence[int], page_width: int) -> bool:
    smallest = min(sides)
    return len(sides) > 1 and smallest >= _DOTTED and smallest > _CROWDED * page_width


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


def _draw_code(canvas: _Canvas, square: Region, ink: Color, seed: int, *, crowded: bool) -> None:
    """Draw a sign for a code: three corners and some dots, always the same for one ``seed``.

    One that is too small for corners is only a ring. So is a small one on a crowded page, where
    corners would not tell to which code they belong.

    The corners of a real code are 7 dots wide. These never are, so no camera takes it for one.
    """

    side = square.width
    sizes = ((14, 5), (7, 3), (7 if crowded else _DOTTED, 2), (0, side))
    corner = next(size for least, size in sizes if side >= least)
    starts = {(0, 0), (side - corner, 0), (0, side - corner)}
    dice = Random(seed)
    for y in range(side):
        for x in range(side):
            inside = next(
                (
                    (x - left, y - top)
                    for left, top in starts
                    if left - 1 <= x <= left + corner and top - 1 <= y <= top + corner
                ),
                None,
            )
            dotted = dice.random() < 0.5
            if dotted if inside is None else _is_corner_dot(*inside, corner):
                canvas.fill(Region(square.x + x, square.y + y, 1, 1), ink)


def _is_corner_dot(x: int, y: int, size: int) -> bool:
    """A ring, with a dot in it when it is large enough."""
    if not (0 <= x < size and 0 <= y < size):
        return False
    return {x, y} & {0, size - 1} != set() or 2 <= min(x, y) <= max(x, y) <= size - 3


def _colours_of(widget: Widget, names: Sequence[str]) -> list[Color]:
    """The colours that the stylesheet gives to these parts of a drawing."""
    return [widget.get_component_styles(name).color for name in names]


class PageFan(Widget):
    """Papers that lie over each other, as large as there is room for."""

    COMPONENT_CLASSES = {"page-fan--paper", "page-fan--ink", "page-fan--shadow"}
    ALLOW_SELECT = False

    fan: reactive[Fan | None] = reactive(None)

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        look = self._look()
        if self.fan is None or not self.fan.papers or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=look.ground.rich_color))
        return _draw_fan(self.fan, width, height, look)[y]

    def _look(self) -> _Look:
        return _Look(
            self.background_colors[1],
            *_colours_of(self, ("page-fan--paper", "page-fan--ink", "page-fan--shadow")),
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
    look: _Look,
    warning: Color,
) -> tuple[Strip, ...]:
    canvas = _Canvas(width, height, look.ground)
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
    drawing = _PageDrawing(canvas, area, 0, look)
    words = _number_words(number, pages, planned=planned)
    passphrase = warning if document.holds_passphrase else None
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
    }
    DEFAULT_CSS = """
    PageView {
        width: 1fr;
        height: 1fr;

        & > .page-view--paper {
            color: $paper;
        }
        & > .page-view--ink {
            color: $ink;
        }
        & > .page-view--behind {
            color: $dim;
        }
        & > .page-view--warning {
            color: $warning;
        }
    }
    """
    ALLOW_SELECT = False

    document: reactive[Document | None] = reactive(None)
    number: reactive[int] = reactive(1)
    planned: reactive[bool] = reactive(False)

    def render_line(self, y: int) -> Strip:
        width, height = self.size
        look = _Look(
            self.background_colors[1],
            *_colours_of(self, ("page-view--paper", "page-view--ink", "page-view--behind")),
        )
        if self.document is None or not 0 <= y < height:
            return Strip.blank(width, Style(bgcolor=look.ground.rich_color))
        (warning,) = _colours_of(self, ("page-view--warning",))
        lines = _draw_document(
            self.document, self.number, self.planned, width, height, look, warning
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
_BAR_PLACE, _BAR_TRAIL = 0.65, (0.4, 0.25, 0.12)
# How much of the ground is seen through a pile that is not kept.
_FADED: Mapping[PaperState, float] = {"given up": 0.62, "unsaved": 0.8}

_WALL_PARTS = (
    *("paper", "ink", "behind", "empty", "empty-behind", "label", "empty-label", "making-label"),
    *("making", "checked", "failed", "warning"),
)
_KINDS: tuple[DocumentKind, ...] = get_args(DocumentKind)


class _WallLook(NamedTuple):
    """The colours of a wall. ``kinds`` has one for each kind of document, in their order."""

    page: _Look
    empty: Color
    empty_behind: Color
    label: Color
    empty_label: Color
    making_label: Color
    making: Color
    checked: Color
    failed: Color
    warning: Color
    kinds: tuple[Color, ...]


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
    piles: tuple[Pile, ...], planned: bool, width: int, height: int, look: _WallLook
) -> tuple[Strip, ...]:
    canvas = _Canvas(width, height, look.page.ground)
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

    def __init__(self, canvas: _Canvas, x: int, y: int, size: _WallSize, look: _WallLook) -> None:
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
            self.canvas.shade(self._whole(pile), look.page.ground.with_alpha(_FADED[pile.state]))
        self._draw_label(pile)

    def _whole(self, pile: Pile) -> Region:
        """The place of the paper together with its edge."""
        return Region(*self.area.offset, self.size.pile_width(pile), self.area.height)

    def _draw_page(self, pile: Pile, seed: int, planned: bool) -> None:
        document, look = pile.document, self.look.page
        drawing = _PageDrawing(self.canvas, self.area, 0, look)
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
            passphrase=self.look.warning if document.holds_passphrase else None,
        )
        own = document.page.paper
        paper = look.paper if own is None else Color.parse(own)
        self._draw_edge(pile, paper, paper.blend(look.shadow, 0.85))

    def _draw_bar(self, pile: Pile) -> None:
        """Draw a bar with a line in it across the pile, and its light on the lines above."""

        whole, look = self._whole(pile), self.look
        bar = self.lines[int(_BAR_PLACE * len(self.lines))]
        for above, strength in enumerate(_BAR_TRAIL, 1):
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
            color: $ink;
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
        paper, ink, behind, *others = _colours_of(
            self, [f"page-wall--{part}" for part in _WALL_PARTS]
        )
        kinds = _colours_of(self, [f"page-wall--{kind}" for kind in _KINDS])
        look = _WallLook(_Look(ground, paper, ink, behind), *others, kinds=tuple(kinds))
        return _draw_wall(self.piles, self.planned, width, height, look)[y]


# Two rows of the picture make one line.
_LOGO = """\
.......#####..................##..##......
.....##########..........###..##..##......
...##############......#####..##..##......
..################....#######.............
.######......######..######...###.##..##..
.#####........#####.######....###.##..##..
#####...........##.######.........##..##..
#####.............#####...................
####.............#####.............###.###
####............######.#...........###.###
#####..........######.###..........###.###
#####.........######.#####......##........
.#####.......######..######.....##..##....
..################....############..##....
...##############......#########..........
....###########..........#######.##.......
......######................####..#.......
..........................................
""".splitlines()


class Logo(Widget):
    """The loop that falls apart into squares."""

    COMPONENT_CLASSES = {"logo--start", "logo--end"}
    ALLOW_SELECT = False

    def render_line(self, y: int) -> Strip:
        width, _ = self.size
        ground = self.background_colors[1]
        if not 0 <= y < len(_LOGO) // 2:
            return Strip.blank(width, Style(bgcolor=ground.rich_color))
        start, end = _colours_of(self, ("logo--start", "logo--end"))
        colours = Gradient((0, start), (1, end))

        def cell(column: int, upper: str, lower: str) -> Segment:
            colour = colours.get_color(column / (len(_LOGO[0]) - 1))
            halves = [colour if dot == "#" else ground for dot in (upper, lower)]
            style = Style(color=halves[0].rich_color, bgcolor=halves[1].rich_color)
            return Segment("▀", style)

        pairs = zip(_LOGO[2 * y], _LOGO[2 * y + 1], strict=True)
        cells = [cell(column, *pair) for column, pair in enumerate(pairs)]
        return Strip(cells).adjust_cell_length(width, Style(bgcolor=ground.rich_color))


__all__ = [
    "Arrangement",
    "BlankPapers",
    "Document",
    "Fan",
    "Logo",
    "PageFan",
    "PageView",
    "PageWall",
    "Paper",
    "PaperState",
    "Pile",
    "PrintedBand",
    "PrintedCode",
    "PrintedPage",
    "SetupPapers",
    "SetupPicture",
    "SheetRow",
]
