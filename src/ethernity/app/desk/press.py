"""What a run looks like while it works: every page in its place, then the test of the key.

Nothing here is ahead of the run. A page turns grey when it was drawn and white when it was read
back without a fault, and a line of the test turns green when that part of the test has passed.
The screen gives the facts. What moves here only eases a change that has already happened.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence, Set
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import accumulate, groupby, takewhile
from math import ceil
from time import monotonic
from typing import NamedTuple

from rich.style import Style
from textual.app import ComposeResult
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region, Size
from textual.message import Message
from textual.reactive import reactive
from textual.strip import Strip
from textual.timer import Timer

from ethernity.app.desk.pictures import (
    Canvas,
    CanvasLine,
    Document,
    Look,
    PageDrawing,
    PageWall,
    PaperState,
    PassphraseLook,
    Pile,
    WallLook,
    letters_of,
)
from ethernity.tasks.file_scan import format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind
from ethernity.tasks.run_progress import SheetPart
from ethernity.tasks.shown_text import shown_text

# Seconds that a page takes to turn white, and a line of the test to turn green.
_WHITENS, _SWEEPS = 0.3, 0.35
# Seconds that all pages are white before the test takes their place, and that the opened backup
# is there before the screen is told.
_ALL_WHITE, _STAYS_OPEN = 0.6, 3.2
_FRAMES = 20
# How much is seen of a page that is drawn and not checked, of a sheet that the test does without,
# of one that it still waits for, and of pages that the run will not keep.
_DRAWN, _SPARE, _UNREAD, _GIVEN_UP = 0.3, 0.3, 0.75, 0.55
_NARROWEST_PAGE, _WIDEST_PAGE = 2, 26
# From here on a page is drawn as the wall of piles does it. A narrower one is only a sign.
_DRAWN_FROM = 10
_BETWEEN_GROUPS = 3


@dataclass(frozen=True, slots=True)
class PdfPlaces:
    """One PDF with a place for each of its pages: how many are drawn, how many were read back."""

    pile: Pile
    drawn: int = 0
    checked: int = 0


@dataclass(frozen=True, slots=True)
class TestedFile:
    """A file of the backup that the test opened."""

    name: str
    size: int


@dataclass(frozen=True, slots=True)
class TestFacts:
    """How far the test of the key is, and what it is made with.

    - ``sheets`` are the recovery sheets, and ``parts`` says of each what the test does with it.
      Without sheets the passphrase itself is the key.
    - ``key_is_back`` is True once the sheets gave the passphrase back.
    - ``backup_is_open`` is True once the backup was opened. Then ``files`` are in it.
    - ``failed`` is True when the run failed at this test.
    """

    backup: Pile | None = None
    sheets: tuple[Pile, ...] = ()
    parts: tuple[SheetPart, ...] = ()
    key_is_back: bool = False
    backup_is_open: bool = False
    failed: bool = False
    files: tuple[TestedFile, ...] = ()


# Small pages


class _Picture(NamedTuple):
    """A small page on a canvas of its own, and how many half lines of it are the page."""

    canvas: Canvas
    rows: int


def _halves(columns: int, ratio: float) -> int:
    return max(1, round(columns * ratio))


@lru_cache(maxsize=256)
def _picture_of(
    document: Document, columns: int, look: Look, passphrase: PassphraseLook, named: bool = True
) -> _Picture:
    page = document.page
    rows = _halves(columns, page.height_mm / page.width_mm)
    canvas = Canvas(columns, (rows + 1) // 2, look.ground)
    if columns < _DRAWN_FROM:
        for y, line in enumerate(_sign_of(document, columns, rows, look)):
            canvas.halves[y][:] = line
        return _Picture(canvas, rows)
    PageDrawing(canvas, Region(0, 0, columns, rows), 0, look).draw(
        page,
        document.name if named else "",
        0,
        kind=document.kind,
        passphrase=passphrase if document.holds_passphrase else None,
    )
    return _Picture(canvas, rows)


def _sign_of(document: Document, columns: int, rows: int, look: Look) -> list[list[Color]]:
    """A page of a few cells: its band, and squares for its codes or lines for its text."""

    page = document.page
    paper = look.paper if page.paper is None else Color.parse(page.paper)
    ink = look.ink if page.ink is None else Color.parse(page.ink)
    dark, grey = paper.blend(ink, 0.62), paper.blend(ink, 0.32)
    lines = [[paper] * columns for _ in range(rows)]
    if page.band is not None:
        lines[0] = [Color.parse(page.band.fill)] * columns
    elif page.rule is not None:
        lines[0] = [paper.blend(Color.parse(page.rule), 0.5)] * columns
    if columns < 4 or rows < 4:
        return lines
    if document.kind == "inventory" or not page.codes:
        _sign_text(lines, dark if document.kind == "inventory" else grey, grey)
    elif len(page.codes) == 1 or max(code.width for code in page.codes) > 0.3:
        _sign_one_code(lines, dark, grey)
    else:
        _sign_codes(lines, dark)
    return lines


def _sign_text(lines: list[list[Color]], first: Color, others: Color) -> None:
    """Lines of text. ``first`` is the colour of the cell that each begins with."""

    for line in lines[2:-1:2]:
        line[1:-1] = [first, *[others] * (len(line) - 3)]


def _sign_one_code(lines: list[list[Color]], dark: Color, grey: Color) -> None:
    columns, rows = len(lines[0]), len(lines)
    side = min(columns - 2, rows - 3, max(3, columns // 2))
    left = (columns - side) // 2
    for y in range(side):
        for x in range(side):
            is_middle = side > 2 and 0 < x < side - 1 and 0 < y < side - 1
            lines[2 + y][left + x] = grey if is_middle else dark


def _sign_codes(lines: list[list[Color]], dark: Color) -> None:
    columns, rows = len(lines[0]), len(lines)
    side = 1 if columns < 8 else 2
    for y in range(2, rows - side, side + 1):
        for x in range(1, columns - side, side + 1):
            for down in range(side):
                lines[y + down][x : x + side] = [dark] * side


def _lay(canvas: Canvas, x: int, y: int, picture: _Picture, ground: Color, seen: float) -> None:
    shown = picture if seen >= 1 else _faded(picture, ground, seen)
    canvas.put(x, y, shown.canvas, rows=shown.rows, through=ground)


# Hundreds of pages are seen equally well, so each is mixed with the ground only once.
@lru_cache(maxsize=64)
def _faded(picture: _Picture, ground: Color, seen: float) -> _Picture:
    canvas = Canvas(picture.canvas.area.width, picture.canvas.area.height // 2, ground)
    canvas.put(0, 0, picture.canvas, rows=picture.rows, seen=seen, through=ground)
    return _Picture(canvas, picture.rows)


def _clipped(words: str, room: int) -> str:
    """The words as far as they fit into ``room`` cells, with a sign when some are left out."""

    letters = letters_of(shown_text(words))
    if sum(cells for _, cells in letters) <= room:
        return "".join(letter for letter, _ in letters)
    if room < 1:
        return ""
    kept, used = [], 0
    for letter, cells in letters:
        used += cells
        if used > room - 1:
            break
        kept.append(letter)
    return "".join(kept) + "…"


def _let_run(timer: Timer | None, runs: bool) -> None:
    if timer is not None:
        if runs:
            timer.resume()
        else:
            timer.pause()


class _Drawing(PageWall):
    """A picture that fills its place, with the colours of the wall of piles.

    ``clock`` tells the seconds. A test gives its own and calls ``step_on``.
    """

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        self._clock = clock
        self._lines: Sequence[CanvasLine] = ()
        self._strips: tuple[Strip, ...] = ()
        # Whether the step before this one still moved. Then one more draw follows, the last one.
        self._is_unfinished = False
        self._ticks: Timer | None = None
        self._is_seen = False

    def on_mount(self) -> None:
        self._ticks = self.set_interval(1 / _FRAMES, self.step_on, pause=True)

    def on_show(self) -> None:
        self._is_seen = True
        self.step_on()

    def on_hide(self) -> None:
        self._is_seen = False
        _let_run(self._ticks, False)

    def step_on(self) -> None:
        """Draw the next moment, and once more after the last one that moved, however late.

        Only a draw that was asked for here can be the last one. Textual also draws a picture
        for the sake of its neighbours, and shows nothing of that.
        """
        moving = self.is_moving()
        goes_on = moving or self._is_unfinished
        if goes_on:
            self.refresh()
        self._is_unfinished = moving
        _let_run(self._ticks, goes_on and self._is_seen)

    def is_moving(self) -> bool:
        return False

    @property
    def is_still(self) -> bool:
        return self.app.animation_level == "none"

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return container.height

    def render_lines(self, crop: Region) -> list[Strip]:
        width, height = self.size
        look = self.wall_look()
        canvas = Canvas(width, height, look.page.ground)
        if width > 0 and height > 0:
            self.draw(canvas, width, height, look)
        self._keep_strips(canvas.lines())
        return super().render_lines(crop)

    def _keep_strips(self, lines: Sequence[CanvasLine]) -> None:
        """Make the strips of these lines. Most did not change since the last moment."""

        if len(lines) == len(self._lines):
            before = zip(lines, self._lines, self._strips, strict=True)
            strips = [strip if line == old else line.strip() for line, old, strip in before]
        else:
            strips = [line.strip() for line in lines]
        self._lines, self._strips = lines, tuple(strips)

    def render_line(self, y: int) -> Strip:
        if 0 <= y < len(self._strips):
            return self._strips[y]
        return Strip.blank(self.size.width, Style(bgcolor=self.background_colors[1].rich_color))

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        raise NotImplementedError


# Every page in its place


class _Group(NamedTuple):
    """Where the pages of one PDF are: the first one, how many go beside each other, the width."""

    x: int
    y: int
    beside: int
    width: int


class GridLayout(NamedTuple):
    """Where every page is. ``each`` pages share one place, more than one only with very many.

    ``pdfs`` says how many PDFs each group has: more than one when there are so many PDFs of one
    page that there is no room for a name above each.
    """

    columns: int
    along: int
    down: int
    each: int
    groups: tuple[_Group, ...]
    size: Size
    pdfs: tuple[int, ...]


@lru_cache(maxsize=32)
def grid_layout(
    pages: tuple[int, ...],
    words: tuple[int, ...],
    ratio: float,
    width: int,
    height: int,
    kinds: tuple[DocumentKind, ...] = (),
) -> GridLayout:
    """The largest pages with which all of them fit. ``words`` is the least width of each PDF.

    When there are too many PDFs for that, those of one page that follow each other are in one
    group. ``kinds`` are the kinds of the PDFs, and only those of one kind come together.
    """

    layout = _largest(pages, words, ratio, width, height)
    if _fits(layout, width, height):
        return layout
    pdfs = _joined(pages, kinds or ("sheet",) * len(pages))
    starts = list(accumulate(pdfs, initial=0))[:-1]
    joined = _largest(
        [pages[start] if count == 1 else count for start, count in zip(starts, pdfs, strict=True)],
        [max(words[start : start + count]) for start, count in zip(starts, pdfs, strict=True)],
        ratio,
        width,
        height,
    )
    return joined._replace(pdfs=pdfs) if _fits(joined, width, height) else layout


def _fits(layout: GridLayout, width: int, height: int) -> bool:
    return layout.size.width <= width and layout.size.height <= height


def _joined(pages: Sequence[int], kinds: Sequence[DocumentKind]) -> tuple[int, ...]:
    """How many PDFs come together in each group: those of one page and one kind in a row."""

    groups: list[int] = []
    for (count, _), run in groupby(zip(pages, kinds, strict=True)):
        alike = len(list(run))
        groups += [alike] if count == 1 else [1] * alike
    return tuple(groups)


def _largest(
    pages: Sequence[int], words: Sequence[int], ratio: float, width: int, height: int
) -> GridLayout:
    """The largest pages with which these groups fit, or the smallest when none do."""

    for columns in range(min(_WIDEST_PAGE, width), _NARROWEST_PAGE - 1, -1):
        for loose in (1, 0) if columns < 6 else (1,):
            tried = _try(pages, words, ratio, width, columns, 1, loose)
            if _fits(tried, width, height):
                return tried
    each = 2
    while True:
        tried = _try(pages, words, ratio, width, _NARROWEST_PAGE, each, 0)
        if tried.size.height <= height or each >= max(pages):
            return tried
        each += 1


def _try(
    pages: Sequence[int],
    words: Sequence[int],
    ratio: float,
    width: int,
    columns: int,
    each: int,
    loose: int,
) -> GridLayout:
    halves = _halves(columns, ratio)
    along = columns + (2 if columns > 9 else 1)
    down = (halves + 2) // 2
    most = max(1, (width - columns) // along + 1)
    groups: list[_Group] = []
    x = y = row_height = widest = 0
    for count, least in zip(pages, words, strict=True):
        places = max(1, ceil(count / each))
        beside = min(places, most)
        wide = max(beside * along - (along - columns), least)
        high = 1 + (ceil(places / beside) - 1) * down + (halves + 1) // 2
        if x and x + wide > width:
            x, y, row_height = 0, y + row_height + loose, 0
        groups.append(_Group(x, y, beside, wide))
        widest, row_height = max(widest, x + wide), max(row_height, high)
        x += wide + _BETWEEN_GROUPS
    size = Size(widest, y + row_height)
    return GridLayout(columns, along, down, each, tuple(groups), size, (1,) * len(groups))


class PageGrid(_Drawing):
    """Every page of every PDF in a place of its own. Nothing moves: a page only changes colour."""

    pdfs: reactive[tuple[PdfPlaces, ...]] = reactive(())

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__(clock)
        # When each page was first seen as checked: the PDF, then the number of the page.
        self._checked: dict[tuple[int, int], float] = {}

    def watch_pdfs(self, before: tuple[PdfPlaces, ...], pdfs: tuple[PdfPlaces, ...]) -> None:
        now = self._clock()
        seen = {
            (index, number)
            for index, pdf in enumerate(pdfs)
            for number in range(1, pdf.checked + 1)
        }
        # A PDF with another number of pages than was counted is not the one that was there.
        same = {
            index
            for index, (old, pdf) in enumerate(zip(before, pdfs, strict=False))
            if _pages(old) == _pages(pdf)
        }
        # A page that is no longer checked belongs to a new run.
        self._checked = {
            page: when for page, when in self._checked.items() if page in seen and page[0] in same
        }
        for page in seen:
            self._checked.setdefault(page, now)
        if self._is_seen:
            self.step_on()

    @property
    def all_checked_since(self) -> float | None:
        """When the last page turned white. None while one is not."""
        if not self.pdfs or any(pdf.checked < _pages(pdf) for pdf in self.pdfs):
            return None
        return max(self._checked.values(), default=None)

    def is_moving(self) -> bool:
        last = max(self._checked.values(), default=None)
        return last is not None and self._whiteness(last) < 1

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        if not self.pdfs:
            return
        page = self.pdfs[0].pile.document.page
        layout = grid_layout(
            tuple(map(_pages, self.pdfs)),
            tuple(2 + len(pdf.pile.short_label) for pdf in self.pdfs),
            page.height_mm / page.width_mm,
            width,
            height,
            tuple(pdf.pile.document.kind for pdf in self.pdfs),
        )
        left = max(0, (width - layout.size.width) // 2)
        top = max(0, (height - layout.size.height) // 2)
        first = 0
        for group, count in zip(layout.groups, layout.pdfs, strict=True):
            place = group._replace(x=left + group.x, y=top + group.y)
            self._draw_group(canvas, range(first, first + count), place, layout, look)
            first += count

    def _draw_group(
        self,
        canvas: Canvas,
        members: range,
        group: _Group,
        layout: GridLayout,
        look: WallLook,
    ) -> None:
        """Draw a PDF, or several of one page as if they were one. ``members`` are their places."""

        pdfs = self.pdfs[members.start : members.stop]
        pdf = pdfs[0] if len(pdfs) == 1 else _as_one(pdfs)
        pages = _pages(pdf)
        picture = _picture_of(pdf.pile.document, layout.columns, look.page, look.passphrase, False)
        kept = _GIVEN_UP if pdf.pile.state == "given up" else 1.0
        for place in range(ceil(pages / layout.each)):
            last = min(pages, (place + 1) * layout.each)
            x = group.x + place % group.beside * layout.along
            y = 2 * (group.y + 1 + place // group.beside * layout.down)
            seen = _DRAWN if last <= pdf.drawn else 0.0
            if last <= pdf.checked:
                page = (members.start, last) if len(pdfs) == 1 else (members[last - 1], 1)
                seen += (1 - seen) * self._whiteness(self._checked[page])
            _lay(canvas, x, y, picture, look.unchecked, seen * kept)
        self._draw_words(canvas, pdf, group.x, 2 * group.y, group.width, look)

    def _whiteness(self, when: float) -> float:
        """How white a page is that was checked then, from 0 to 1."""
        return 1.0 if self.is_still else min(1.0, (self._clock() - when) / _WHITENS)

    def _draw_words(
        self, canvas: Canvas, pdf: PdfPlaces, x: int, y: int, width: int, look: WallLook
    ) -> None:
        pile, pages = pdf.pile, _pages(pdf)
        is_now = pile.state in ("checking", "preparing")
        is_dim = pile.state in ("empty", "given up")
        sign, colour = "■", look.of_kind(pile.document.kind)
        # The run can stop in the middle of a PDF. What is given up then was not all checked.
        if pile.state == "checked" or (pile.state == "given up" and pdf.checked >= pages):
            sign, colour = "✓", look.checked
        if is_dim:
            colour = look.empty_label
        name = pile.label if 2 + len(pile.label) <= width else pile.short_label
        ink = look.empty_label if is_dim else look.making_label if is_now else look.label
        canvas.write(x, y, sign, colour)
        canvas.write(x + 2, y, name, ink, bold=is_now)
        if pages == 1:
            return
        count = f"{pdf.checked} of {pages}" if pile.state == "checking" else f"{pages} pages"
        if 2 + len(name) + 2 + len(count) > width:
            count = str(pages)
        if 2 + len(name) + 2 + len(count) <= width:
            canvas.write(x + width - len(count), y, count, look.label if is_now else ink)


def _pages(pdf: PdfPlaces) -> int:
    return pdf.pile.document.pages or 1


def _as_one(pdfs: Sequence[PdfPlaces]) -> PdfPlaces:
    """Several PDFs of one page and one kind as if they were the pages of one.

    The run makes them in their order. A page counts only when all before it do.
    """

    first = pdfs[0].pile
    pile = replace(
        first,
        document=replace(first.document, pages=len(pdfs)),
        label=_name_of_all(first.label),
        short_label=_name_of_all(first.short_label),
        state=_state_of_all({pdf.pile.state for pdf in pdfs}),
    )
    return PdfPlaces(
        pile,
        drawn=sum(1 for _ in takewhile(lambda pdf: pdf.drawn, pdfs)),
        checked=sum(1 for _ in takewhile(lambda pdf: pdf.checked, pdfs)),
    )


def _name_of_all(label: str) -> str:
    """The name of several documents, from that of the first: "Sheets" from "Sheet 1"."""
    return f"{label.rstrip('0123456789 ')}s"


def _state_of_all(states: Set[PaperState]) -> PaperState:
    if len(states) == 1:
        return next(iter(states))
    # Between two of them the run is still at the group. When it stops, it keeps none of them.
    return "given up" if "given up" in states else "checking"


# The test of the key

# Every "#" is a half cell.
_KEY = (
    "..#####............",
    ".#######...........",
    "###...###..........",
    "##.....############",
    "##.....############",
    "###...###....##.##.",
    ".#######.....##.##.",
    "..#####............",
)
_KEY_MIDDLE = 4
_CARD_BAND = 1
_CORNERS = {
    "ew": "━",
    "ns": "┃",
    "sw": "┓",
    "nw": "┛",
    "en": "┗",
    "es": "┏",
    "nsw": "┫",
    "ens": "┣",
    "esw": "┳",
    "enw": "┻",
    "ensw": "╋",
}
_WAYS = {(1, 0): ("e", "w"), (0, 1): ("s", "n"), (0, -1): ("n", "s")}
# The steps of the test that are not a sheet.
_KEY_STEP, _BACKUP_STEP = -1, -2


class _Line(NamedTuple):
    """The cells that a line of the test goes through, from its start on."""

    cells: tuple[tuple[int, int], ...]


def _path(x: int, y: int, bus: int, middle: int, end: int) -> _Line:
    """From a sheet to the line that all share, along it, and to the key."""

    step = 1 if middle > y else -1
    return _Line(
        (
            *((column, y) for column in range(x, bus)),
            *((bus, row) for row in range(y, middle, step)),
            *((column, middle) for column in range(bus, end)),
        )
    )


def _write_label(
    canvas: Canvas, middle: int, line: int, words: str, look: WallLook, *, sign: str = ""
) -> None:
    """Write the words below a part of the picture. With a tick or a cross they are bold."""

    x = middle - (len(words) + 2 * bool(sign)) // 2
    if sign:
        canvas.write(x, 2 * line, sign, look.checked if sign == "✓" else look.failed)
        x += 2
    canvas.write(x, 2 * line, words, look.making_label if sign else look.label, bold=bool(sign))


class _Passphrase:
    """The words that the run still has. They are not read from a page, so this is not one."""

    width = 14
    count = 1
    _WORDS = ("••••  •••••", "•••••  ••••", "••••••  •••", "•••  ••••••", "•••••  ••••")

    def __init__(self, look: WallLook) -> None:
        self.look = look

    def draw(self, canvas: Canvas, x: int, height: int) -> tuple[list[int], None]:
        look, lines = self.look, len(self._WORDS) + 2
        y = height // 2 - lines // 2
        canvas.fill(Region(x, 2 * y, self.width, 2 * lines), look.empty)
        for index, words in enumerate(self._WORDS, 1):
            canvas.write(x + 1, 2 * (y + index), words, look.making)
        words = "Passphrase"
        canvas.write(x + (self.width - len(words)) // 2, 2 * (y + lines), words, look.making_label)
        return [y + lines // 2], None


class _Cards:
    """The recovery sheets below each other. Small ones have only their number."""

    def __init__(self, facts: TestFacts, read: Sequence[bool], size: Size, look: WallLook) -> None:
        self.sheets, self.parts, self.read, self.look = facts.sheets, facts.parts, read, look
        page = facts.sheets[0].document.page
        self.ratio = page.height_mm / page.width_mm
        count, (width, height) = len(facts.sheets), size
        self.columns = next(
            (
                columns
                for columns in range(24, 8, -1)
                if count * (_halves(columns, self.ratio) // 2 + 1) + count - 1 <= height
                and columns <= max(10, width // 6)
            ),
            0,
        )
        self.width = max(self.columns, 2 + max(len(pile.short_label) for pile in facts.sheets))
        self.count = count
        if not self.columns:
            self.width = 6
            most = max(2, height // 3)
            self.count = count if count <= most else most - 1

    def draw(self, canvas: Canvas, x: int, height: int) -> tuple[list[int], int | None]:
        """Draw them. Returns the line at the middle of each, and that of those only counted."""

        high = _halves(self.columns, self.ratio) // 2 + 1 if self.columns else 2
        spare = height - self.count * high - (0 if self.count == len(self.sheets) else 2)
        between = min(2 if self.columns else 1, max(0, spare // max(1, self.count - 1)))
        used = self.count * (high + between) - between
        y = max(0, (height - used) // 2)
        middles = []
        for index in range(self.count):
            part = self.parts[index]
            is_read = part == "read" and self.read[index]
            seen = 1.0 if is_read else _SPARE if part == "spare" else _UNREAD
            if self.columns:
                self._draw_page(canvas, index, x, y, seen, is_read)
            else:
                self._draw_number(canvas, index, x, y, seen, is_read)
            middles.append(y + (high - 1) // 2)
            y += high + between
        if self.count == len(self.sheets):
            return middles, None
        more = f"+{len(self.sheets) - self.count}"
        canvas.write(x, 2 * y, more, self.look.empty_label)
        return middles, y

    def _draw_page(
        self, canvas: Canvas, index: int, x: int, y: int, seen: float, is_read: bool
    ) -> None:
        look, pile = self.look, self.sheets[index]
        rows = _halves(self.columns, self.ratio) // 2 * 2
        picture = _picture_of(pile.document, self.columns, look.page, look.passphrase)
        cut = _Picture(picture.canvas, min(rows, picture.rows))
        through = look.unchecked if self.parts[index] == "spare" else look.unchecked + look.unread
        _lay(canvas, x + (self.width - self.columns) // 2, 2 * y, cut, through, seen)
        words, middle = pile.short_label, x + self.width // 2
        if self.parts[index] == "spare":
            canvas.write(middle - len(words) // 2, 2 * (y + rows // 2), words, look.empty_label)
        else:
            _write_label(canvas, middle, y + rows // 2, words, look, sign="✓" if is_read else "")

    def _draw_number(
        self, canvas: Canvas, index: int, x: int, y: int, seen: float, is_read: bool
    ) -> None:
        look = self.look
        ground = look.unchecked_card
        if self.parts[index] != "spare":
            ground += look.unread
        canvas.fill(Region(x, 2 * y, 6, 4), ground.blend(look.page.paper, seen))
        band = look.checked if is_read else look.of_kind("sheet")
        canvas.fill(Region(x, 2 * y, 6, _CARD_BAND), ground.blend(band, seen))
        canvas.write(x + 2, 2 * y + 2, str(index + 1), look.page.ink, bold=True)


class KeyTestPicture(_Drawing):
    """The sheets that are needed, the key they make, and the backup that it opens."""

    facts: reactive[TestFacts] = reactive(TestFacts())

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__(clock)
        # When each step that has passed begins to show: a sheet by its place, the key, the backup.
        self._shown: dict[int, float] = {}

    def watch_facts(self, facts: TestFacts) -> None:
        passed = self._passed(facts)
        self._shown = {step: when for step, when in self._shown.items() if step in passed}
        for step in passed:
            if step not in self._shown:
                # One after the other, so that each can be seen.
                last = max(self._shown.values(), default=float("-inf"))
                self._shown[step] = max(self._clock(), last + _SWEEPS)
        self.refresh()
        if self._is_seen:
            self.step_on()

    @staticmethod
    def _passed(facts: TestFacts) -> list[int]:
        steps = [index for index, part in enumerate(facts.parts) if part == "read"]
        if facts.key_is_back:
            steps.append(_KEY_STEP)
        if facts.backup_is_open:
            steps.append(_BACKUP_STEP)
        return steps

    @property
    def open_since(self) -> float | None:
        """When the opened backup was all there. None before that."""
        when = self._shown.get(_BACKUP_STEP)
        if when is None:
            return None
        whole = when if self.is_still else when + 2 * _SWEEPS
        return whole if self._clock() >= whole else None

    def is_moving(self) -> bool:
        if self.facts.backup is None or self.is_still:
            return False
        # A line that the test is at has a light that runs along it.
        is_waiting = not self.facts.failed and _BACKUP_STEP not in self._shown
        # The backup opens after its line is there.
        ends = ((step, _SWEEPS if step == _BACKUP_STEP else 0.0) for step in self._shown)
        return is_waiting or any(self._part(step, after) < 1 for step, after in ends)

    def _part(self, step: int, after: float = 0.0) -> float:
        """How far a step is on the screen, from 0 to 1."""
        when = self._shown.get(step)
        if when is None:
            return 0.0
        if self.is_still:
            return 1.0
        return max(0.0, min(1.0, (self._clock() - when - after) / _SWEEPS))

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        facts = self.facts
        if facts.backup is None:
            return
        read = [self._part(index) > 0 for index in range(len(facts.parts))]
        cards = (
            _Cards(facts, read, Size(width, height), look) if facts.sheets else _Passphrase(look)
        )
        times = 1 + (width >= 110 and height >= 36) + (width >= 190 and height >= 56)
        key = Size(len(_KEY[0]) * times, len(_KEY) * times)
        page = facts.backup.document.page
        ratio = page.height_mm / page.width_mm
        gap = max(5, min(14, (width - cards.width - key.width) // 9))
        columns = min(64, width - cards.width - key.width - 2 * gap - 2)
        while columns > 4 and _halves(columns, ratio) > 2 * (height - 3):
            columns -= 1
        whole = cards.width + key.width + 2 * gap + 2 + columns
        left = max(0, (width - whole) // 2)

        places, counted_at = cards.draw(canvas, left, height)
        middle = places[0] if len(places) == 1 else height // 2
        key_x = left + cards.width + gap + 1
        self._draw_key(canvas, key_x, 2 * middle - _KEY_MIDDLE * times + 1, times, look)
        bus = left + cards.width + 1 + gap // 2
        starts = self._starts(places, counted_at)
        paths = {
            index: _path(left + cards.width + 1, row, bus, middle, key_x - 1)
            for index, row in starts.items()
        }
        self._draw_paths(canvas, paths, look)
        page_x = key_x + key.width + gap + 1
        last = _Line(tuple((x, middle) for x in range(key_x + key.width + 1, page_x - 1)))
        self._draw_line(canvas, last, _BACKUP_STEP, self._is_at(_BACKUP_STEP), look, _straight)
        self._draw_backup(canvas, facts.backup, Region(page_x, 0, columns, height), ratio, look)

    def _starts(self, places: Sequence[int], counted_at: int | None) -> dict[int, int]:
        """The line at which the path of each sheet that is needed starts, by its place.

        The sheets that are only counted have one path together, that of the last of them. It is
        there once the test has come to them.
        """

        parts, shown = self.facts.parts, len(places)
        if not parts:
            return dict(enumerate(places))
        starts = {index: row for index, row in enumerate(places) if parts[index] != "spare"}
        counted = [index for index in range(shown, len(parts)) if parts[index] != "spare"]
        now = self._sheet_now()
        if counted_at is not None and counted and (now is None or now >= shown):
            starts[counted[-1]] = counted_at
        return starts

    def _sheet_now(self) -> int | None:
        """The sheet that the test is at. The run reads them in their order."""
        parts = self.facts.parts
        return parts.index("awaited") if "awaited" in parts else None

    def _is_at(self, step: int) -> bool:
        """Whether the test is at the key or at the backup: all before it have passed."""

        facts = self.facts
        if step in self._shown or self._sheet_now() is not None:
            return False
        if step == _KEY_STEP:
            return bool(facts.sheets)
        return facts.key_is_back or not facts.sheets

    def _draw_key(self, canvas: Canvas, x: int, y: int, times: int, look: WallLook) -> None:
        facts = self.facts
        # Without sheets the passphrase is the key, and the run has it.
        part = self._part(_KEY_STEP) if facts.sheets else 1.0
        colour = look.empty_behind.blend(look.making, part)
        has_failed = facts.failed and self._is_at(_KEY_STEP)
        if has_failed:
            colour = look.failed
        for down, row in enumerate(_KEY):
            for along, sign in enumerate(row):
                if sign == "#":
                    canvas.fill(Region(x + along * times, y + down * times, times, times), colour)
        middle = x + len(_KEY[0]) * times // 2
        below = (y + len(_KEY) * times) // 2 + 2
        is_back = bool(facts.sheets) and part > 0
        _write_label(canvas, middle, below, "Key", look, sign="×" if has_failed else "✓" * is_back)

    def _draw_paths(self, canvas: Canvas, paths: dict[int, _Line], look: WallLook) -> None:
        ways: dict[tuple[int, int], set[str]] = {}
        for path in paths.values():
            for (x, y), (after_x, after_y) in zip(path.cells, path.cells[1:], strict=False):
                out, back = _WAYS[after_x - x, after_y - y]
                ways.setdefault((x, y), set()).add(out)
                ways.setdefault((after_x, after_y), set()).add(back)

        def sign(cell: tuple[int, int]) -> str:
            return _CORNERS.get("".join(sorted(ways.get(cell, ()))), "━")

        if not self.facts.sheets:
            # The passphrase is the key. Nothing was tested to get it.
            for path in paths.values():
                for x, y in path.cells:
                    canvas.write(x, 2 * y, sign((x, y)), look.making)
            return
        now = self._sheet_now()
        # The path of a sheet that is only counted is that of the last one.
        at = None if now is None else now if now in paths else max(paths)

        def layer(index: int) -> tuple[bool, float]:
            return self.facts.failed and index == at, self._part(index)

        # Those that were read lie on top, the one that came last above the others. But no line
        # that has passed goes on to the key above the one that failed.
        for index in sorted(paths, key=layer):
            self._draw_line(canvas, paths[index], index, index == at, look, sign)

    def _draw_line(
        self,
        canvas: Canvas,
        line: _Line,
        step: int,
        is_next: bool,
        look: WallLook,
        sign: Callable[[tuple[int, int]], str],
    ) -> None:
        part = self._part(step)
        reached = part * len(line.cells)
        light = (self._clock() * 0.8 % 1.3 - 0.15) * len(line.cells)
        for index, cell in enumerate(line.cells):
            colour = look.empty_behind
            if index < reached:
                colour = look.checked
            elif is_next and self.facts.failed:
                colour = look.failed
            elif is_next:
                near = 0.6 if self.is_still else max(0.0, 1 - abs(index - light) / 4)
                colour = colour.blend(look.making, near)
            elif cell in canvas.letters and part == 0:
                continue
            canvas.write(cell[0], 2 * cell[1], sign(cell), colour)

    def _draw_backup(
        self, canvas: Canvas, pile: Pile, room: Region, ratio: float, look: WallLook
    ) -> None:
        columns, height = room.width, room.height
        rows = _halves(columns, ratio) // 2 * 2
        top = max(0, (height - rows // 2 - 2) // 2)
        area = Region(room.x, 2 * top, columns, rows)
        opened = self._part(_BACKUP_STEP, _SWEEPS)
        files = self.facts.files
        if opened < 1 or not files:
            picture = _picture_of(pile.document, columns, look.page, look.passphrase)
            cut = _Picture(picture.canvas, min(rows, picture.rows))
            seen = _UNREAD + (1 - _UNREAD) * opened
            _lay(canvas, room.x, 2 * top, cut, look.unchecked + look.unread, seen)
        if opened > 0 and files:
            _FileList(canvas, area, pile, look).draw(files, round(opened * rows / 2))
        middle, below = room.x + columns // 2, top + rows // 2 + 1
        if opened <= 0:
            _write_label(canvas, middle, below, "Backup", look)
            return
        words = "Backup"
        if files:
            words = format_count(len(files), "file")
            total = format_size(sum(file.size for file in files))
            if len(words) + len(total) + 4 <= columns:
                words = f"{words}, {total}"
        _write_label(canvas, middle, below, words, look, sign="✓")


class _FileList:
    """The names of the files, on the paper of the backup."""

    def __init__(self, canvas: Canvas, area: Region, pile: Pile, look: WallLook) -> None:
        self.canvas, self.area = canvas, area
        page = pile.document.page
        self.paper = look.page.paper if page.paper is None else Color.parse(page.paper)
        self.ink = look.page.ink if page.ink is None else Color.parse(page.ink)

    def draw(self, files: Sequence[TestedFile], lines: int) -> None:
        """Draw the first ``lines`` lines of the list."""

        canvas, area = self.canvas, self.area
        canvas.fill(Region(area.x, area.y, area.width, 2 * lines), self.paper)
        room = area.width - 4
        spread = 2 if 2 * len(files) + 1 <= area.height // 2 else 1
        most = max(1, (area.height // 2 - 3 + spread) // spread)
        shown = files if len(files) <= most else files[: most - 1]
        rows = [(file.name, format_size(file.size)) for file in shown]
        if len(shown) < len(files):
            rows.append((f"+{len(files) - len(shown)} more", ""))
        has_size = room >= 24
        grey = self.paper.blend(self.ink, 0.6)
        for index, (name, size) in enumerate(rows):
            line = 1 + index * spread
            if line >= lines:
                break
            space = room - (len(size) + 2 if has_size else 0)
            canvas.write(area.x + 2, area.y + 2 * line, _clipped(name, space), self.ink, bold=True)
            if has_size:
                canvas.write(area.right - 2 - len(size), area.y + 2 * line, size, grey)


def _straight(_: tuple[int, int]) -> str:
    return "━"


class Press(Container):
    """The pages while they are made and checked, then the test of the key.

    The screen says with ``testing`` that the run is at the test. The pages stay for a moment
    when all are white, then the test takes their place. ``Through`` tells the screen that the
    opened backup was there long enough to be read.
    """

    DEFAULT_CSS = """
    Press {
        width: 1fr;
        height: 1fr;
        padding: 1 2;

        PageGrid, KeyTestPicture {
            width: 1fr;
            height: 1fr;
            padding: 0;
        }
        KeyTestPicture {
            display: none;
        }
        &.-testing {
            PageGrid {
                display: none;
            }
            KeyTestPicture {
                display: block;
            }
        }
    }
    """

    class Through(Message):
        """The backup was open for a while."""

    pdfs: reactive[tuple[PdfPlaces, ...]] = reactive(())
    test: reactive[TestFacts] = reactive(TestFacts())
    testing: reactive[bool] = reactive(False, init=False)

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        self._clock = clock
        self._testing_since: float | None = None
        self._told = False
        self._ticks: Timer | None = None
        self._is_seen = False

    def compose(self) -> ComposeResult:
        yield PageGrid(self._clock).data_bind(Press.pdfs)
        yield KeyTestPicture(self._clock).data_bind(facts=Press.test)

    def on_mount(self) -> None:
        self._ticks = self.set_interval(1 / _FRAMES, self.step_on, pause=True)

    def on_show(self) -> None:
        self._is_seen = True
        self.step_on()

    def on_hide(self) -> None:
        self._is_seen = False
        _let_run(self._ticks, False)

    def watch_testing(self, testing: bool) -> None:
        self._testing_since = self._clock() if testing else None
        self._told = False
        self.step_on()

    def watch_test(self) -> None:
        self._wait_on()

    def step_on(self) -> None:
        """Show the picture that the moment asks for, and tell when the opened backup was read."""

        pictures = self.query(KeyTestPicture)
        if not pictures:
            return
        now = self._clock()
        self.set_class(self._shows_test(now), "-testing")
        opened = pictures.first().open_since
        if self.testing and not self._told and opened is not None and now - opened >= _STAYS_OPEN:
            self._told = True
            self.post_message(self.Through())
        self._wait_on()

    def _wait_on(self) -> None:
        """Look at the clock only while there is a moment to wait for."""

        is_reading = self.test.backup_is_open and not self._told
        waits = self.testing and (is_reading or not self.has_class("-testing"))
        _let_run(self._ticks, waits and self._is_seen)

    def _shows_test(self, now: float) -> bool:
        if self._testing_since is None:
            return False
        if not self.pdfs or self.app.animation_level == "none":
            return True
        # With pages that never all turned white the test does not wait for them.
        white = self.query_one(PageGrid).all_checked_since or self._testing_since
        return now - max(white, self._testing_since) >= _ALL_WHITE


__all__ = [
    "GridLayout",
    "KeyTestPicture",
    "PageGrid",
    "PdfPlaces",
    "Press",
    "TestFacts",
    "TestedFile",
    "grid_layout",
]
