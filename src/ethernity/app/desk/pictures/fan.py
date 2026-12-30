"""Overlapping paper previews for Home and first setup."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, NamedTuple, TypeAlias

from rich.style import Style
from textual.geometry import Region
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from ethernity.app.desk.pictures.canvas import Canvas, blend, colours_of
from ethernity.app.desk.pictures.layout import page_rows
from ethernity.app.desk.pictures.page import Look, PageDrawing
from ethernity.app.desk.printing.page_sketch import PageSketch
from ethernity.page_sizes import A4_WIDTH_MM


@dataclass(frozen=True, slots=True)
class Paper:
    """One paper of a fan. ``name`` stands on it when it is too narrow for its title."""

    page: PageSketch
    name: str


Arrangement: TypeAlias = Literal["backup", "restore", "add_files", "replace", "rebuild", "kit"]


@dataclass(frozen=True, slots=True)
class Fan:
    """Papers, and how they lie. The arrangement says which place the first one has, and so on."""

    arrangement: Arrangement
    papers: tuple[Paper, ...]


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
# How much darker a paper gets with each layer that it lies further back.
_DARKER = 0.04


@lru_cache(maxsize=16)
def _draw_fan(fan: Fan, width: int, height: int, look: Look) -> tuple[Strip, ...]:
    canvas = Canvas(width, height, look.ground)
    places = _PLACES[fan.arrangement][: len(fan.papers)]
    unit, left, top = _room_for(places, width, height)
    _paint_fan(canvas, look, fan.papers, places, unit, left, top)
    return canvas.strips()


def _paint_fan(
    canvas: Canvas,
    look: Look,
    papers: tuple[Paper, ...],
    places: Sequence[_Place],
    unit: float,
    left: float,
    top: float,
    *,
    ratio: float | None = None,
) -> None:
    """Paint from back to front. Setup scales the whole fan to its first paper."""
    layers = sorted(zip(places, papers, strict=False), key=lambda pair: pair[0].layer)
    for seed, (place, paper) in enumerate(layers):
        page = paper.page
        area = _area_of(place, ratio or page.height_mm / page.width_mm, unit, left, top)
        _draw_shadow(canvas, area, look)
        darker = (len(layers) - 1 - seed) * _DARKER
        drawing = PageDrawing(canvas, area, darker, look, beside=place.width < 1)
        drawing.draw(page, "" if place.above else paper.name, seed)


def _area_of(place: _Place, ratio: float, unit: float, left: float, top: float) -> Region:
    """Where a paper lies on the canvas. ``ratio`` is its height in widths of it."""

    columns = round(place.width * unit)
    rows = page_rows(columns, ratio)
    if place.above is None:
        # Rounded by itself, so that the papers are as far apart at every place of the first.
        y = 2 * (round(top) + round(place.y * unit))
    else:
        whole = page_rows(round(unit), ratio)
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
                canvas.fill(area, blend(look.paper, darkness))
            _write_size(canvas, area, picture, look)
        case Fan(papers=papers):
            _paint_fan(canvas, look, papers, _SETUP_PLACES, unit, left, top, ratio=down / across)
        case SheetRow(page=page, sheets=sheets, needed=needed):
            # The numbers make each code look the same as on the question before.
            beside = lay(_SETUP_PLACES[0])
            PageDrawing(canvas, beside, 0, look).draw(page.page, page.name, 3)
            ratio = down / across
            shorter = page_rows(round(unit), ratio) - page_rows(round(_SHEET_WIDTH * unit), ratio)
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
