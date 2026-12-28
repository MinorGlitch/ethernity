"""The paper that is tested: the light goes over it, then each code shows whether it was read.

Nothing here is ahead of the test. The paper is blank while the scan is read, because nobody knows
yet which page it is. Then it is drawn as it was printed, and its codes turn green or red one after
the other. That only eases what the test has already found out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from math import ceil
from time import monotonic
from typing import Literal, NamedTuple

from rich.cells import cell_len
from textual.color import Color
from textual.geometry import Region
from textual.reactive import reactive

from ethernity.app.desk.drawing import Drawing, clipped, half_lines, paper_and_ink
from ethernity.app.desk.pictures import (
    LIGHT_PLACE,
    LIGHT_TRAIL,
    Canvas,
    Look,
    PageDrawing,
    PrintedPage,
    WallLook,
)
from ethernity.app.desk.small_codes import Codes, SmallCodes, small_codes
from ethernity.page_sizes import A4_HEIGHT_MM, A4_WIDTH_MM
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.page_test import TestedPaper

# Seconds that the light takes to go down the paper, that the print takes to show, that one code
# takes to turn, and that all codes together take at most.
_SWEEP, _INK, _TURNS, _ALL_TURN = 1.1, 0.35, 0.15, 0.9
# How strong the light is on its own line and on those above it.
_LIGHT = (0.85, *LIGHT_TRAIL)
# How much of its colour a code has, one that is missing, and a whole paper: one with a sign in its
# middle, one on which a code is missing, and one with a large cross on it.
_CODE, _MISSING, _WHOLE, _BAD, _USELESS = 0.6, 0.9, 0.6, 0.25, 0.35
# The width of a paper with words below it, of the smallest one, and of one that shows its print.
_LABELLED, _NARROWEST, _PRINTED_FROM = 8, 3, 22
# The next width after the smallest one. On four cells a sign can't be in the middle.
_NEXT = 5
# How wide a paper can be, and that it can be wider when it has this part of the height or less.
_WIDEST, _MOST_HEIGHT = 64, 0.85
# The smallest code with a cross on it, the smallest paper with a drawn one and not a letter, and
# the smallest cross with thick lines.
_SIGN_FROM, _DRAWN_FROM, _THICK_FROM = 5, 7, 7
# The dots of a tick on a paper with an even number of cells. A letter has no middle place there.
_TICK = ((0, 1), (1, 2), (2, 1), (3, 0))
# How dark the paper is while nothing is printed on it.
_BLANK = 0.12
# The free cells between two labels.
_BETWEEN_LABELS = 2
_A4 = A4_HEIGHT_MM / A4_WIDTH_MM
_WHAT = {"backup": "Page", "sheet": "Shard", "signing_sheet": "Key shard"}


@dataclass(frozen=True, slots=True)
class ShownPaper:
    """A paper of the scan, and what it looks like. ``page`` is None when nobody can say.

    ``full`` is the same page with all codes that it has room for, when it can have more of them.
    """

    paper: TestedPaper
    page: PrintedPage | None
    full: PrintedPage | None = None

    @property
    def printed_codes(self) -> _PrintedCodes | None:
        """Where they are printed. None when nobody knows that of every one."""

        page = self.page
        if page is None or not page.codes or len(page.codes) < self.paper.codes:
            return None
        return _PrintedCodes(page.codes, (self.full or page).codes, _ratio_of(page))


class _PrintedCodes(NamedTuple):
    """The codes of a page, those that it has when it is full, and how high it is for its width."""

    codes: Codes
    full: Codes
    ratio: float


@dataclass(frozen=True, slots=True)
class ScanFacts:
    """What is known about the scan.

    - ``example`` is a page as it was printed, for the time before a scan was chosen.
    - ``reading`` is True while the scan is read.
    - ``papers`` were found in it. Empty when there were none.
    - ``over`` is True once the test has ended. ``problem`` says why no paper was found then.
    """

    example: PrintedPage | None = None
    reading: bool = False
    papers: tuple[ShownPaper, ...] = ()
    over: bool = False
    problem: str = ""


class _Print(NamedTuple):
    """A page on a canvas of its own. ``codes`` are their places, empty when they aren't known."""

    canvas: Canvas
    rows: int
    codes: tuple[Region, ...]


class _Known(NamedTuple):
    """What a page looks like, and when it is full, and how many codes the test counts on it."""

    page: PrintedPage
    full: PrintedPage | None
    count: int


@lru_cache(maxsize=256)
def _print_of(
    known: _Known, columns: int, look: Look, small: tuple[Region, ...], goes_up: bool
) -> _Print:
    """Draw a page. ``small`` are the places of its codes when it is a small one."""

    page, full, count = known
    rows = _rows_of(columns, _ratio_of(page))
    canvas = Canvas(columns, (rows + 1) // 2, look.ground)
    area = Region(0, 0, columns, rows)
    if columns >= _PRINTED_FROM:
        drawing = PageDrawing(canvas, area, 0, look)
        drawing.draw(page, "", 0, full=full)
        codes = drawing.code_places
        # The picture of a page can have fewer codes than the page. Then none is shown as another.
        return _Print(canvas, rows, codes[:count] if len(codes) >= count else ())
    paper, ink = paper_and_ink(page, look)
    canvas.fill(area, paper)
    if page.band is not None:
        canvas.fill(Region(0, 0, columns, 2 if columns > 5 else 1), Color.parse(page.band.fill))
    elif page.rule is not None:
        # It goes up with the codes of the scan, so that none of them hangs on it.
        canvas.fill(
            Region(0, 0 if goes_up else 1, columns, 1), paper.blend(Color.parse(page.rule), 0.5)
        )
    for code in small:
        canvas.fill(code, paper.blend(ink, 0.32))
    return _Print(canvas, rows, small)


@lru_cache(maxsize=32)
def _plain(ratio: float, columns: int, look: Look) -> _Print:
    """A paper of which nobody knows what is printed on it: a few grey lines."""

    rows = _rows_of(columns, ratio)
    canvas = Canvas(columns, (rows + 1) // 2, look.ground)
    canvas.fill(Region(0, 0, columns, rows), look.paper)
    margin = max(1, columns // 8)
    grey = look.paper.blend(look.ink, 0.18)
    for index, y in enumerate(range(2 * margin, rows - 2 * margin, 4 if columns > 9 else 2)):
        width = (columns - 2 * margin) * (4, 4, 3, 4, 2)[index % 5] // 4
        canvas.fill(Region(margin, y, width, 1), grey)
    return _Print(canvas, rows, ())


def _prints_of(
    papers: Sequence[ShownPaper], layout: _Layout, ratio: float, look: Look
) -> list[_Print]:
    """Each paper with its codes, or without them when they have no room there."""

    columns = layout.columns
    prints = []
    for shown in papers:
        if shown.page is None:
            prints.append(_plain(ratio, columns, look))
            continue
        printed, small = shown.printed_codes, None
        if printed is not None and layout.has_codes:
            small = _codes_on(printed, columns, layout.goes_up)
        places = small.places[: shown.paper.codes] if small is not None else ()
        known = _Known(shown.page, shown.full, shown.paper.codes)
        prints.append(_print_of(known, columns, look, places, layout.goes_up))
    return prints


def _codes_on(printed: _PrintedCodes, columns: int, goes_up: bool) -> SmallCodes | None:
    rows = _rows_of(columns, printed.ratio)
    return small_codes(printed.codes, printed.full, columns, rows, goes_up=goes_up)


class _Layout(NamedTuple):
    """Where the papers are. Only the first ``shown`` have a place, more than that don't fit.

    ``is_labelled`` is True when each has room for words below it. ``has_codes`` is False when the
    papers are too small for the codes of a page. ``goes_up`` is True when these begin right below
    the band, because only there they have room, or are in the middle.
    """

    columns: int
    beside: int
    along: int
    down: int
    shown: int
    x: int
    y: int
    is_labelled: bool
    has_codes: bool = True
    goes_up: bool = False


def _layout(count: int, width: int, height: int, ratio: float) -> _Layout:
    """The largest papers with which all fit. With too many, as many of the smallest as fit.

    Every paper has a line below it for its words, or for its number alone.
    """

    widest = max(_WIDEST, int(2 * _MOST_HEIGHT * height / ratio))
    for columns in range(min(widest, width), _NEXT - 1, -1):
        tried = _try(columns, count, width, height, ratio)
        if tried.shown == count:
            return tried
    smallest = _try(_NARROWEST, count, width, height, ratio)
    if smallest.shown == count:
        return smallest
    # One line says how many are left out.
    return _try(_NARROWEST, count, width, height - 1, ratio)


def _fitted(layout: _Layout, papers: Sequence[ShownPaper]) -> _Layout:
    """The same places with papers that are slightly narrower, when only those suit the codes.

    That is a width at which the codes of every page have room, are in the middle, and are as large
    as they can be, in this order. No paper loses its words by that.
    """

    printed = frozenset(codes for shown in papers if (codes := shown.printed_codes) is not None)
    if layout.columns >= _PRINTED_FROM and printed:
        return layout
    # A page with a single code, such as a shard, has room for it nearly always.
    columns, has_codes, goes_up = _best_width(
        frozenset(one for one in printed if len(one.full) > 1) or printed, layout.columns
    )
    cut = layout.columns - columns
    return layout._replace(
        columns=columns, x=layout.x + (cut + 1) // 2, has_codes=has_codes, goes_up=goes_up
    )


@lru_cache(maxsize=256)
def _best_width(pages: frozenset[_PrintedCodes], widest: int) -> tuple[int, bool, bool]:
    """The width, whether the codes have room there, and whether they go up.

    They do that when more of them have room then, or are in the middle.
    """

    best = (0, 0, 0, False, 0)
    for columns in range(widest, _NARROWEST, -1) if pages else ():
        for goes_up in (False, True):
            found = [small for one in pages if (small := _codes_on(one, columns, goes_up))]
            if found:
                centred = sum(small.is_centred for small in found)
                side = min(small.side for small in found)
                best = max(best, (len(found), centred, side, not goes_up, columns))
    if best[0]:
        return best[-1], True, not best[-2]
    # Every paper has one sign, and that is a letter. It is in the middle of an odd number of cells.
    is_cut = widest % 2 == 0
    return widest - is_cut, False, False


def _try(columns: int, count: int, width: int, height: int, ratio: float) -> _Layout:
    is_labelled = columns >= _LABELLED
    gap = 4 if columns > 20 else 2 if is_labelled else 1
    lines = ceil(_rows_of(columns, ratio) / 2)
    # With words below there is a free line above them, and one after them when a row follows.
    down = lines + (3 if is_labelled else 1)
    after = 1 if is_labelled else 0
    most = max(1, (width + gap) // (columns + gap))
    room = max(1, (height + after) // down)
    rows = ceil(count / most)
    # Rows of one length, or nearly: no paper is alone on the last one.
    beside = most if rows > room else ceil(count / rows)
    rows = min(rows, room)
    used = beside * (columns + gap) - gap, rows * down - after
    fits = columns <= width and used[1] <= height
    return _Layout(
        columns,
        beside,
        columns + gap,
        down,
        min(count, rows * beside) if fits or columns == _NARROWEST else 0,
        max(0, (width - used[0]) // 2),
        max(0, (height - used[1]) // 2),
        is_labelled,
    )


class ScanPicture(Drawing):
    """The pages and sheets of one scan, each with its codes."""

    facts: reactive[ScanFacts] = reactive(ScanFacts())

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__(clock)
        self._since = clock()

    def watch_facts(self, before: ScanFacts, facts: ScanFacts) -> None:
        if (before.reading, before.papers) != (facts.reading, facts.papers):
            self._since = self._clock()
        self.refresh()
        if self._is_seen:
            self.step_on()

    def is_moving(self) -> bool:
        if self.is_still:
            return False
        return self.facts.reading or (bool(self.facts.papers) and self._age < self._ends)

    @property
    def _age(self) -> float:
        return self._clock() - self._since

    @property
    def _ends(self) -> float:
        most = max((shown.paper.codes for shown in self.facts.papers), default=0)
        return _INK + min(_ALL_TURN, most * _TURNS) + _TURNS

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        facts = self.facts
        if facts.papers:
            self._draw_papers(canvas, width, height, look)
            return
        ratio = _ratio_of(facts.example)
        layout = _layout(1, width, height, ratio)
        example = _example(facts.example)
        if example is not None:
            layout = _fitted(layout, [example])
        place = _place(layout, 0, ratio)
        if facts.problem:
            self._draw_problem(canvas, place, facts.problem, look)
            return
        if example is not None and not (facts.reading or facts.over):
            (shown,) = _prints_of([example], layout, ratio, look.page)
            canvas.put(place.x, place.y, shown.canvas, rows=shown.rows, through=look.empty)
            return
        blank = _blank(look)
        # The paper of a test that was stopped is there, but only just.
        canvas.fill(place, look.empty_behind.blend(blank, 0.35) if facts.over else blank)
        if facts.reading:
            self._draw_light(canvas, place, look)

    def _draw_problem(self, canvas: Canvas, place: Region, problem: str, look: WallLook) -> None:
        shown = _plain(place.height / place.width, place.width, look.page)
        canvas.put(place.x, place.y, shown.canvas, rows=place.height, through=look.empty)
        if min(place.size) >= _DRAWN_FROM:
            _draw_cross(canvas, place, look.failed)
        words = clipped(problem, canvas.area.width - 2)
        _write_label(canvas, place, "×", words, look.failed, look.making_label)

    def _draw_light(self, canvas: Canvas, place: Region, look: WallLook) -> None:
        part = LIGHT_PLACE if self.is_still else self._age / _SWEEP % 1
        row = int(part * (place.height // 2 + len(_LIGHT)))
        for above, strength in enumerate(_LIGHT):
            line = Region(place.x, place.y + 2 * (row - above), place.width, 2)
            if row >= above:
                canvas.tint(line.intersection(place), look.making, strength)

    def _draw_papers(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        papers = self.facts.papers
        ratio = max(_ratio_of(shown.page) for shown in papers)
        layout = _fitted(_layout(len(papers), width, height, ratio), papers)
        chosen = _in_view(papers, layout.shown)
        prints = _prints_of(chosen, layout, ratio, look.page)
        names = _names([shown.paper for shown in chosen], layout.along)
        for index, (shown, printed) in enumerate(zip(chosen, prints, strict=True)):
            paper = shown.paper
            place = _place(layout, index, _ratio_of(shown.page, ratio))
            self._draw_paper(canvas, place, paper, printed, look)
            if self._turned(paper.codes - 1, paper.codes) < 1:
                continue
            sign, colour = ("✓", look.checked) if paper.good else ("×", look.failed)
            if layout.is_labelled:
                _write_label(canvas, place, sign, names[index], colour, look.making_label)
            elif not paper.good and paper.number is not None:
                _write_below(canvas, place, 0, [(str(paper.number), colour)])
        if len(chosen) < len(papers):
            bad = sum(not one.paper.good for one in papers) - sum(
                not one.paper.good for one in chosen
            )
            words = _rest(len(papers) - len(chosen), bad)
            ink = look.failed if bad else look.label
            canvas.write(max(0, (width - len(words)) // 2), 2 * (height - 1), words, ink)

    def _draw_paper(
        self,
        canvas: Canvas,
        place: Region,
        paper: TestedPaper,
        printed: _Print,
        look: WallLook,
    ) -> None:
        inked = 1.0 if self.is_still else min(1.0, self._age / _INK)
        canvas.put(
            place.x,
            place.y,
            printed.canvas,
            rows=printed.rows,
            seen=inked,
            through=_blank(look),
        )
        if not printed.codes:
            self._mark_whole(canvas, place, paper, look)
            return
        is_small = place.width < _PRINTED_FROM
        if is_small and not paper.good:
            canvas.tint(place, look.failed, self._turned(0, 1) * _BAD)
        for index, code in enumerate(printed.codes):
            turned = self._turned(index, paper.codes)
            square = code.translate(place.offset)
            if index in paper.read:
                canvas.tint(square, look.checked, turned * _CODE)
            else:
                canvas.tint(square, look.failed, turned * _MISSING)
                if square.width >= _SIGN_FROM and turned >= 1:
                    _draw_cross(canvas, square, look.page.paper)

    def _mark_whole(
        self, canvas: Canvas, place: Region, paper: TestedPaper, look: WallLook
    ) -> None:
        """Say of the whole paper whether it is good."""

        turned = self._turned(0, 1)
        colour = look.checked if paper.good else look.failed
        has_drawn_cross = not paper.good and min(place.size) >= _DRAWN_FROM
        canvas.tint(place, colour, turned * (_USELESS if has_drawn_cross else _WHOLE))
        if turned < 1:
            return
        if has_drawn_cross:
            _draw_cross(canvas, place, look.failed)
        elif place.width >= 3 and place.height >= 3:
            _put_sign(canvas, place, "✓" if paper.good else "×", look.page.ink)

    def _turned(self, index: int, count: int) -> float:
        """How far the colour of this code is there, from 0 to 1."""

        if self.is_still:
            return 1.0
        each = min(_TURNS, _ALL_TURN / count)
        return max(0.0, min(1.0, (self._age - _INK - index * each) / _TURNS))


def _ratio_of(page: PrintedPage | None, other: float = _A4) -> float:
    return other if page is None else page.height_mm / page.width_mm


def _rows_of(columns: int, ratio: float) -> int:
    return max(2, half_lines(columns, ratio))


def _place(layout: _Layout, index: int, ratio: float) -> Region:
    return Region(
        layout.x + index % layout.beside * layout.along,
        2 * (layout.y + index // layout.beside * layout.down),
        layout.columns,
        _rows_of(layout.columns, ratio),
    )


def _blank(look: WallLook) -> Color:
    return look.page.paper.blend(look.page.shadow, _BLANK)


def _put_sign(canvas: Canvas, place: Region, sign: Literal["✓", "×"], ink: Color) -> None:
    """Put a small sign exactly into the middle of a place: a letter, or one that is drawn."""

    if place.width % 2:
        canvas.write(place.x + place.width // 2, _middle_line(place), sign, ink, bold=True)
        return
    if sign == "×":
        _draw_cross(canvas, place, ink)
        return
    left, top = place.x + (place.width - 4) // 2, place.y + (place.height - 2) // 2
    for x, y in _TICK:
        canvas.fill(Region(left + x, top + y, 1, 1), ink)


def _middle_line(place: Region) -> int:
    """The upper half of the line that is in the middle of a place, or nearest to it."""
    return (place.y + place.height // 2) // 2 * 2


def _cross_side(place: Region) -> int:
    """How large a drawn cross is in this place, so that it is in its middle."""

    side = min(place.width, place.height) // 2 + 1
    return side + (place.width - side) % 2


def _draw_cross(canvas: Canvas, place: Region, colour: Color) -> None:
    """Draw a large cross into the middle of a place."""

    side = _cross_side(place)
    thick = max(2, side // 6) if side >= _THICK_FROM else 1
    left, top = place.x + (place.width - side) // 2, place.y + (place.height - side) // 2
    for step in range(side - thick + 1):
        for x in (left + step, left + side - thick - step):
            canvas.fill(Region(x, top + step, thick, thick), colour)


def _write_label(
    canvas: Canvas, place: Region, sign: str, words: str, colour: Color, ink: Color
) -> None:
    _write_below(canvas, place, 1, [(f"{sign} ", colour), (words, ink)])


def _write_below(
    canvas: Canvas, place: Region, free: int, words: Sequence[tuple[str, Color]]
) -> None:
    """Write words below the middle of a paper, with this many free lines between."""

    width = cell_len("".join(part for part, _ in words).rstrip())
    x = max(0, min(place.x + (place.width - width) // 2, canvas.area.width - width))
    y = place.y + 2 * (ceil(place.height / 2) + free)
    for part, colour in words:
        canvas.write(x, y, part, colour, bold=True)
        x += cell_len(part)


def _names(papers: Sequence[TestedPaper], along: int) -> list[str]:
    """What stands below each paper after its sign: the longest words that fit below every one.

    ``along`` is how far it is from one paper to the next.
    """

    *longer, shortest, numbers = zip(*map(_names_of, papers), strict=True)
    for words in (*longer, shortest):
        if _have_room(words, along - _BETWEEN_LABELS):
            return list(words)
    # A page and a shard can have the same number. So their names may stand closer together.
    are_alike = len({(paper.kind, paper.fault) for paper in papers}) > 1
    for words in (shortest, numbers) if are_alike else (numbers,):
        if _have_room(words, along - 1):
            return list(words)
    return [""] * len(papers)


def _have_room(words: Sequence[str], room: int) -> bool:
    return max(map(cell_len, words)) + 2 <= room


def _names_of(paper: TestedPaper) -> tuple[str, ...]:
    """Six ways to name a paper, the longest first, and the last is its number alone.

    A key shard has a long name. So it loses a word before the pages beside it do.
    """

    if paper.fault == "damaged":
        return *["Damaged shard"] * 3, *["Damaged"] * 2, ""
    if paper.fault == "another":
        return "From another backup", *["Another backup"] * 2, *["Other"] * 2, ""
    number = str(paper.number)
    name = f"{_WHAT[paper.kind]} {number}"
    whole = f"{name} of {paper.total}"
    codes = "" if paper.good else f", {len(paper.read)} of {paper.codes} codes"
    is_key = paper.kind == "signing_sheet"
    shorter, short = (name, f"Key {number}") if is_key else (whole, name)
    return f"{whole}{codes}", whole, shorter, name, short, number


def _rest(count: int, bad: int) -> str:
    """The words for the papers that there is no room for."""

    words = format_count(count, "more page")
    if not bad:
        return words
    return f"{words}, not good yet" if bad == count else f"{words}, {bad} not good yet"


def _example(page: PrintedPage | None) -> ShownPaper | None:
    """A page that nobody has tested, as a paper."""

    if page is None:
        return None
    return ShownPaper(TestedPaper("backup", codes=len(page.codes)), page)


def _in_view(papers: Sequence[ShownPaper], room: int) -> Sequence[ShownPaper]:
    """Those that there is room for. The ones that need attention are never left out first."""

    if len(papers) <= room:
        return papers
    order = sorted(range(len(papers)), key=lambda index: papers[index].paper.good)
    return [papers[index] for index in sorted(order[:room])]


__all__ = ["ScanFacts", "ScanPicture", "ShownPaper"]
