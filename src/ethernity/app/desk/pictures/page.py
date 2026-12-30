"""Paint one miniature page, either as a small symbol or with its printed layout."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice, product
from random import Random
from typing import NamedTuple

from rich.style import Style
from textual.color import Color
from textual.geometry import Region, Size
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget

from ethernity.app.desk.pictures import layout
from ethernity.app.desk.pictures.canvas import Canvas, blend, colours_of
from ethernity.app.desk.printing.page_sketch import Mark, PageSketch
from ethernity.jobs.shared.documents import DocumentKind


@dataclass(frozen=True, slots=True, kw_only=True)
class Document:
    """One PDF: the page of it to show, and how many it has. None while they are not counted.

    ``name`` stands on the page when it is too narrow for its title. ``holds_passphrase`` is True
    when the passphrase is printed on it, so that this paper alone opens the backup.
    """

    kind: DocumentKind
    page: PageSketch
    name: str
    pages: int | None
    holds_passphrase: bool = False


# From this width on the large page is drawn as it is printed, with its whole title. Below it, it
# has only its short name and the simple drawing.
_WIDE = 22
# A smaller paper beside the large one is a sign for its document. It is drawn as it is printed
# only from this width on: below it, its codes would be blots and its boxes pale blocks. Until
# then it has the simple drawing and its short name, however wide it is.
_WIDE_BESIDE = 40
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
# The half cells that the number of a page takes at its bottom: its line, and half a line above.
_NUMBER_LINES = 3
# Something that would differ from the paper by less than this part of the whole range of a
# colour is left out. It would be a pale blot, not a box or a line. What is thinner than small has
# to differ more: twice as much at half the size.
_TOLD_APART = 0.05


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

    def draw(
        self,
        page: PageSketch,
        name: str,
        seed: int,
        *,
        kind: DocumentKind | None = None,
        number: Sequence[str] = (),
        passphrase: PassphraseLook | None = None,
        full: PageSketch | None = None,
    ) -> tuple[Region, ...]:
        """Draw the page and return the absolute code regions in scan order.

        Use the first page number that fits on the last line.

        ``passphrase`` has the colours of the place where the passphrase is printed, if it is.
        ``full`` is the same page with all codes that it has room for. A page with its print then
        has each of its codes exactly where that one has it.
        """

        paper = self._colour(page.paper, self.look.paper)
        ink = self._colour(page.ink, self.look.ink)
        number_ink = paper.blend(self._ink_of_subtitle(page), 0.7)
        room = self.area.width - 2 * self.margin
        footer = next((words for words in number if len(words) <= room), "")
        self.canvas.fill(self.area, paper)
        if not (page.marks and self.printed):
            self._draw_number(footer, number_ink)
            end = self.area.height - (2 if footer else 1)
            return self._draw_simple(page, name, seed, end, paper, ink, kind, passphrase)

        end = self.area.height - (_NUMBER_LINES if footer else 0)
        printed = layout.printed_layout(page, self.area.size, self.margin, end, full or page)
        title = printed.title_area
        marks = _Marks(self.canvas, self.area, title, paper, 1 - self.darkness.a)
        for mark, region in printed.marks:
            marks.draw(mark, region, self._colour(mark.colour, self.look.ink))
        codes = self._draw_codes(printed.codes, paper, ink, seed)
        self._write(title.x, title.y, printed.title, ink, bold=True)
        self._draw_number(footer, number_ink, clears=paper)
        if passphrase is not None:
            self._draw_passphrase(self.area.height - 2, passphrase)
        return codes

    def _draw_simple(
        self,
        page: PageSketch,
        name: str,
        seed: int,
        end: int,
        paper: Color,
        ink: Color,
        kind: DocumentKind | None,
        passphrase: PassphraseLook | None,
    ) -> tuple[Region, ...]:
        """Draw a page that is too narrow to show its print, or of which no print is known.

        That is its name, then lines for text, rows for a table, or its codes, as large as they
        can be. It ends above the half cell ``end``.
        """

        # Grey is for what can't be read at this size. Ink that is thinner looks lighter.
        grey, light_grey = paper.blend(ink, 0.4), paper.blend(ink, 0.2)
        top = self._draw_head(page, name, paper, ink)
        if kind == "inventory":
            self._draw_table(top, end, grey, light_grey)
            return ()
        if passphrase is not None:
            end = self._draw_passphrase(end, passphrase)
        if not page.codes:
            self._draw_text(top, end, grey)
            return ()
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
        squares = layout.simple_code_squares(page.codes, self.area.size, body)
        codes = self._draw_codes(squares, paper, ink, seed)
        self._draw_notes_beside(squares[0], grey)
        below = max(square.bottom for square in squares) + 1
        if len(squares) == 1:
            for y in islice(range(below, end, 2), 3):
                self._line(self.margin, y, self.area.width - 2 * self.margin, grey)
        elif below <= self.area.height - 3:
            last = self.area.height - 3
            self._line(self.margin, last, self.area.width - 2 * self.margin, light_grey)

        return codes

    def _draw_codes(
        self, places: Sequence[Region], paper: Color, ink: Color, seed: int
    ) -> tuple[Region, ...]:
        calm = len(places) > _DOTS_MOST_CODES
        codes = tuple(place.translate(self.area.offset) for place in places)
        for index, square in enumerate(codes):
            _draw_code(
                self.canvas, square, paper, ink, 7 * seed + index, calm=calm, veiled=self.under_veil
            )
        return codes

    def _colour(self, own: str | None, usual: Color) -> Color:
        return blend(usual if own is None else Color.parse(own), self.darkness)

    def _line(self, x: int, y: int, width: int, colour: Color) -> None:
        self.canvas.fill(Region(self.area.x + x, self.area.y + y, width, 1), colour)

    def _write(self, x: int, y: int, words: str, ink: Color, *, bold: bool = False) -> None:
        self.canvas.write(self.area.x + x, self.area.y + y, words, ink, bold=bold)

    def _draw_head(self, page: PageSketch, name: str, paper: Color, ink: Color) -> int:
        """Draw the band, the name and the rule. Returns where the rest of the page starts."""

        # The name of a narrow paper may reach its edge: better than no name.
        room = self.area.width - self.margin - (1 if self.wide else 0)
        if page.band is not None:
            fill = self._colour(page.band, self.look.paper)
            self.canvas.fill(Region(*self.area.offset, self.area.width, 2), fill)

        title = layout.short_title(page.title if self.printed else name, room)
        self._write(self.margin, 2, title, ink, bold=True)
        below = 4
        if page.rule is not None:
            rule = self._colour(page.rule, self.look.ink)
            self._line(0, below, self.area.width, paper.blend(rule, _SOFT_RULE))
        return below + 2

    def _ink_of_subtitle(self, page: PageSketch) -> Color:
        return self._colour(page.subtitle_ink or page.ink, self.look.ink)

    def _draw_number(self, words: str, ink: Color, *, clears: Color | None = None) -> None:
        """Clear the footer first on a page where the design prints to the bottom."""

        x = self.area.width - self.margin - len(words)
        if words and clears is not None:
            last = Region(
                self.area.x, self.area.bottom - _NUMBER_LINES, self.area.width, _NUMBER_LINES
            )
            self.canvas.fill(last, clears)
        self._write(x, self.area.height - 2, words, ink)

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
        self.title = layout.title_clearance(title)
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

    def draw(self, mark: Mark, region: Region, colour: Color) -> None:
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
        if thick >= layout.SMALL_MARK:
            strength = 1.0
        if self._shows(colour, strength, [self.paper], thick):
            return True
        return thick >= layout.SMALL_MARK and self._shows(
            colour, strength, self._under(region), thick
        )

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
        if not self._shows(colour, _FRAME_STRENGTH, [self.paper], layout.SMALL_MARK):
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
        for printed in layout.line_rows(region, line):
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

    least = 255 * _TOLD_APART * layout.SMALL_MARK / min(thick, layout.SMALL_MARK)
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
        for least, size in (
            (_LARGE_CORNERS, 5),
            (_RING_CORNERS, 3),
            (layout.CORNER_SIZE, 2),
            (0, 1),
        )
        if side >= least
    )
    starts = ((0, 0), (side - corner, 0), (0, side - corner))
    dotted = side >= (layout.CORNER_SIZE if veiled else _DOTS_FROM)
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


# How many pages are drawn behind a page at most, and how many of a longer document make one more.
_MOST_BEHIND, _PAGES_BEHIND = 5, 12


def _sheets_behind(pages: int | None) -> int:
    """Tell how thick the pile is. While nobody has counted the pages it is a plain one."""
    if pages is None:
        return 2
    return min(pages - 1, 1 + pages // _PAGES_BEHIND, _MOST_BEHIND)


def number_words(number: int, pages: int | None, *, planned: bool) -> tuple[str, ...]:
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
    while columns > 0 and layout.page_rows(columns, ratio) > rows:
        columns -= 1
    if columns <= 0:
        return canvas.strips()
    size = Size(columns, layout.page_rows(columns, ratio))
    top = (2 * height - size.height - behind) // 4
    area = Region((width - columns - behind) // 2, 2 * top, *size)
    paper = look.paper if page.paper is None else Color.parse(page.paper)
    for sheet in range(left, 0, -1):
        # Every other one is darker, so that each can be seen.
        shade = (0.35 if sheet % 2 else 0.75) + 0.04 * sheet
        canvas.fill(area.translate((sheet, sheet)), paper.blend(look.shadow, shade))
    drawing = PageDrawing(canvas, area, 0, look)
    words = number_words(number, pages, planned=planned)
    passphrase = passphrase_look if document.holds_passphrase else None
    drawing.draw(page, document.name, 0, kind=document.kind, number=words, passphrase=passphrase)
    return canvas.strips()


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
