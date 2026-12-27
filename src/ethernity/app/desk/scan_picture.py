"""The paper that is tested: the light goes over it, then each code shows whether it was read.

Nothing here is ahead of the test. The paper is blank while the scan is read, because nobody knows
yet which page it is. Then it is drawn as it was printed, and its codes turn green or red one after
the other. That only eases what the test has already found out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations, pairwise
from math import ceil
from time import monotonic
from typing import NamedTuple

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
from ethernity.page_sizes import A4_HEIGHT_MM, A4_WIDTH_MM
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.page_test import TestedPaper

# Seconds that the light takes to go down the paper, that the print takes to show, that one code
# takes to turn, and that all codes together take at most.
_SWEEP, _INK, _TURNS, _ALL_TURN = 1.1, 0.35, 0.15, 0.9
# How strong the light is on its own line and on those above it.
_LIGHT = (0.85, *LIGHT_TRAIL)
# How much of its colour a code has, one that is missing on a small page, and a whole paper: one
# with a sign in its middle, one on which a code is missing, and one with a large cross on it.
_CODE, _MISSING, _WHOLE, _BAD, _USELESS = 0.6, 0.95, 0.6, 0.25, 0.35
# The width of a paper with words below it, of the smallest one, and of one that shows its print.
_LABELLED, _NARROWEST, _PRINTED_FROM = 8, 3, 22
# A sign can't be in the middle of a paper of four cells. One of three would be far smaller.
_TOO_SMALL_TO_CUT = (_NARROWEST, _NARROWEST + 1)
# How wide a paper can be, and that it can be wider when it has this part of the height or less.
_WIDEST, _MOST_HEIGHT = 64, 0.85
# The smallest code with the letter for a cross on it, and the smallest cross that is drawn. A
# smaller one is a blot.
_SIGN_FROM, _THICK_FROM = 5, 7
# Where the last code of a full page ends at most.
_PRINT_ENDS = 0.95
# How dark the paper is while nothing is printed on it.
_BLANK = 0.12
# The free cells between two labels.
_BETWEEN_LABELS = 2
_A4 = A4_HEIGHT_MM / A4_WIDTH_MM
_WHAT = {"backup": "Page", "sheet": "Shard", "signing_sheet": "Key"}


@dataclass(frozen=True, slots=True)
class ShownPaper:
    """A paper of the scan, and what it looks like. ``page`` is None when nobody can say."""

    paper: TestedPaper
    page: PrintedPage | None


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


@lru_cache(maxsize=256)
def _print_of(page: PrintedPage, columns: int, look: Look, count: int) -> _Print:
    """Draw a page that has ``count`` codes."""

    rows = max(2, half_lines(columns, page.height_mm / page.width_mm))
    canvas = Canvas(columns, (rows + 1) // 2, look.ground)
    area = Region(0, 0, columns, rows)
    if columns >= _PRINTED_FROM:
        drawing = PageDrawing(canvas, area, 0, look)
        drawing.draw(page, "", 0)
        codes = drawing.code_places
    else:
        paper, ink = paper_and_ink(page, look)
        canvas.fill(area, paper)
        if page.band is not None:
            canvas.fill(Region(0, 0, columns, 2 if columns > 5 else 1), Color.parse(page.band.fill))
        elif page.rule is not None:
            canvas.fill(Region(0, 1, columns, 1), paper.blend(Color.parse(page.rule), 0.5))
        codes = _small_codes(page, columns, rows)
        for code in codes[:count]:
            canvas.fill(code, paper.blend(ink, 0.32))
    # The picture of a page can have fewer codes than the page. Then none is shown as another.
    return _Print(canvas, rows, codes[:count] if len(codes) >= count else ())


@lru_cache(maxsize=32)
def _plain(ratio: float, columns: int, look: Look) -> _Print:
    """A paper of which nobody knows what is printed on it: a few grey lines."""

    rows = max(2, half_lines(columns, ratio))
    canvas = Canvas(columns, (rows + 1) // 2, look.ground)
    canvas.fill(Region(0, 0, columns, rows), look.paper)
    margin = max(1, columns // 8)
    grey = look.paper.blend(look.ink, 0.18)
    for index, y in enumerate(range(2 * margin, rows - 2 * margin, 4 if columns > 9 else 2)):
        width = (columns - 2 * margin) * (4, 4, 3, 4, 2)[index % 5] // 4
        canvas.fill(Region(margin, y, width, 1), grey)
    return _Print(canvas, rows, ())


def _prints_of(
    papers: Sequence[ShownPaper], columns: int, ratio: float, look: Look
) -> list[_Print]:
    """All papers in one way: with their codes only when every one has room for its own."""

    prints = [
        _plain(ratio, columns, look)
        if shown.page is None
        else _print_of(shown.page, columns, look, shown.paper.codes)
        for shown in papers
    ]
    if all(printed.codes for shown, printed in zip(papers, prints, strict=True) if shown.page):
        return prints
    return [
        printed if shown.page is None else _print_of(shown.page, columns, look, 0)
        for shown, printed in zip(papers, prints, strict=True)
    ]


class _Grid(NamedTuple):
    """How the codes of a small page are laid: squares of one size, in even columns and rows."""

    side: int
    left: int
    top: int
    down: int
    # Whether as much is free on the left as on the right.
    is_centred: bool


def _small_codes(page: PrintedPage, columns: int, rows: int) -> tuple[Region, ...]:
    """A square for every code on a small page. Empty when there is no room for them."""

    if not page.codes:
        return ()
    if _has_two_sizes(page):
        return _scaled_codes(page, columns, rows)
    if (grid := _grid(page, columns, rows)) is None:
        return ()
    side = grid.side
    return tuple(
        Region(grid.left + x * (side + 1), grid.top + y * grid.down, side, side)
        for x, y in zip(
            _steps([code.x for code in page.codes]),
            _steps([code.y for code in page.codes]),
            strict=True,
        )
    )


def _has_two_sizes(page: PrintedPage) -> bool:
    widths = [code.width for code in page.codes]
    return max(widths) - min(widths) > 0.02


def _grid(page: PrintedPage, columns: int, rows: int) -> _Grid | None:
    """The largest squares with which all codes have room. None when even dots have none.

    A page that is not full has its squares where a full one has them.
    """

    across, down = max(_steps([code.x for code in page.codes])) + 1, _rows_on(page)
    # A page can have a single code. It is not much larger there than among others.
    printed = round(max(code.width for code in page.codes) * columns) + 1

    def side_below(top: int) -> int:
        return min((columns - 1) // across - 1, (rows - top) // down - 1, printed)

    # From the start of a line where that costs nothing: half a line less looks torn.
    top = max((4, 3) if columns > 5 else (2,), key=side_below)
    if (side := side_below(top)) < 1:
        return None
    # Half a line more between the rows, when the last one still has some paper below it.
    apart = 2 if top + down * side + 2 * (down - 1) < rows else 1
    free = columns - across * (side + 1) + 1
    return _Grid(side, free // 2, top, side + apart, free % 2 == 0)


def _rows_on(page: PrintedPage) -> int:
    """How many rows of codes there are on such a page when it is full."""

    lines = sorted({round(code.y, 2) for code in page.codes})
    if len(lines) < 2:
        return 1
    apart = min(after - line for line, after in pairwise(lines))
    height = max(code.height for code in page.codes)
    return max(len(lines), 1 + int((_PRINT_ENDS - height - lines[0]) / apart))


def _scaled_codes(page: PrintedPage, columns: int, rows: int) -> tuple[Region, ...]:
    """Codes of different sizes, each where it is printed. Empty when two of them would touch."""

    places = []
    for code in page.codes:
        # Those of one size stay so, wherever they are.
        side = max(1, round(code.width * columns)), max(1, round(code.height * rows))
        places.append(Region(round(code.x * columns), round(code.y * rows), *side))
    if any(one.grow((1, 1, 1, 1)).overlaps(other) for one, other in combinations(places, 2)):
        return ()
    return tuple(places)


def _steps(places: Sequence[float]) -> list[int]:
    """Which column or row each of these places is in, counted from 0."""

    known = sorted({round(place, 2) for place in places})
    return [known.index(round(place, 2)) for place in places]


class _Layout(NamedTuple):
    """Where the papers are. Only the first ``shown`` have a place, more than that don't fit."""

    columns: int
    beside: int
    along: int
    down: int
    shown: int
    x: int
    y: int

    @property
    def is_labelled(self) -> bool:
        return self.columns >= _LABELLED


def _layout(count: int, width: int, height: int, ratio: float) -> _Layout:
    """The largest papers with which all fit. With too many, as many of the smallest as fit.

    Every paper has a line below it for its words, or for its number alone.
    """

    widest = max(_WIDEST, int(2 * _MOST_HEIGHT * height / ratio))
    for columns in range(min(widest, width), _NARROWEST, -1):
        tried = _try(columns, count, width, height, ratio)
        if tried.shown == count:
            return tried
    smallest = _try(_NARROWEST, count, width, height, ratio)
    if smallest.shown == count:
        return smallest
    # One line says how many are left out.
    return _try(_NARROWEST, count, width, height - 1, ratio)


def _centred(layout: _Layout, papers: Sequence[ShownPaper], ratio: float) -> _Layout:
    """Papers a cell narrower in the same places, when only then their marks are in the middle.

    No code gets smaller by that, and no paper loses its words.
    """

    columns = layout.columns
    if columns >= _PRINTED_FROM or columns in (_LABELLED, *_TOO_SMALL_TO_CUT):
        return layout
    now, then = _squares(papers, columns, ratio), _squares(papers, columns - 1, ratio)
    if None in now:
        # Every paper has one sign in its middle.
        is_better = columns % 2 == 0
    else:
        is_better = now != then and then == {(side, True) for side, _ in filter(None, now)}
    return layout._replace(columns=columns - 1) if is_better else layout


def _squares(
    papers: Sequence[ShownPaper], columns: int, ratio: float
) -> set[tuple[int, bool] | None]:
    """How large the codes are, and whether they are in the middle. None where they lack room."""

    found: set[tuple[int, bool] | None] = set()
    for page in {shown.page for shown in papers if shown.page is not None and shown.page.codes}:
        rows = max(2, half_lines(columns, _ratio_of(page, ratio)))
        if _has_two_sizes(page):
            # They are where they are printed.
            found.add((0, True) if _scaled_codes(page, columns, rows) else None)
        else:
            grid = _grid(page, columns, rows)
            found.add(None if grid is None else (grid.side, grid.is_centred))
    return found


def _try(columns: int, count: int, width: int, height: int, ratio: float) -> _Layout:
    is_labelled = columns >= _LABELLED
    gap = 4 if columns > 20 else 2 if is_labelled else 1
    lines = ceil(max(2, half_lines(columns, ratio)) / 2)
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
        page = facts.example
        ratio = _ratio_of(page)
        layout = _layout(1, width, height, ratio)
        place = _place(layout, 0, ratio)
        if facts.problem:
            self._draw_problem(canvas, place, facts.problem, look)
            return
        if page is not None and not (facts.reading or facts.over):
            shown = _print_of(page, layout.columns, look.page, len(page.codes))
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
        if _cross_side(place) >= _THICK_FROM:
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
        layout = _centred(_layout(len(papers), width, height, ratio), papers, ratio)
        chosen = _in_view(papers, layout.shown)
        prints = _prints_of(chosen, layout.columns, ratio, look.page)
        names = _names([shown.paper for shown in chosen], layout.along - _BETWEEN_LABELS)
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
            words = format_count(len(papers) - len(chosen), "more page")
            canvas.write(max(0, (width - len(words)) // 2), 2 * (height - 1), words, look.label)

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
                has_sign = square.width >= _SIGN_FROM and not is_small
                canvas.tint(square, look.failed, turned * (_CODE if has_sign else _MISSING))
                if turned >= 1:
                    _mark_missing(canvas, square, look)

    def _mark_whole(
        self, canvas: Canvas, place: Region, paper: TestedPaper, look: WallLook
    ) -> None:
        """Say of the whole paper whether it is good."""

        turned = self._turned(0, 1)
        colour = look.checked if paper.good else look.failed
        has_drawn_cross = not paper.good and _cross_side(place) >= _THICK_FROM
        canvas.tint(place, colour, turned * (_USELESS if has_drawn_cross else _WHOLE))
        if turned < 1:
            return
        if has_drawn_cross:
            _draw_cross(canvas, place, look.failed)
        elif place.width >= 3 and place.height >= 3:
            _write_sign(canvas, place, "✓" if paper.good else "×", look.page.ink)

    def _turned(self, index: int, count: int) -> float:
        """How far the colour of this code is there, from 0 to 1."""

        if self.is_still:
            return 1.0
        each = min(_TURNS, _ALL_TURN / count)
        return max(0.0, min(1.0, (self._age - _INK - index * each) / _TURNS))


def _ratio_of(page: PrintedPage | None, other: float = _A4) -> float:
    return other if page is None else page.height_mm / page.width_mm


def _place(layout: _Layout, index: int, ratio: float) -> Region:
    return Region(
        layout.x + index % layout.beside * layout.along,
        2 * (layout.y + index // layout.beside * layout.down),
        layout.columns,
        max(2, half_lines(layout.columns, ratio)),
    )


def _blank(look: WallLook) -> Color:
    return look.page.paper.blend(look.page.shadow, _BLANK)


def _mark_missing(canvas: Canvas, code: Region, look: WallLook) -> None:
    """Put a cross on a code, on a ground of its own colour, so that it is seen on any paper."""

    if code.width < _SIGN_FROM or code.height < _SIGN_FROM:
        # The colour alone. A letter would be in the upper half of so small a square.
        return
    side = _cross_side(code)
    if side < _THICK_FROM:
        middle = Region(code.x + (code.width - 3) // 2, code.y, 3, code.height)
        canvas.fill(Region(middle.x, _middle_line(middle), 3, 2), look.failed)
        _write_sign(canvas, middle, "×", look.page.paper)
        return
    free = (code.width - side) // 2 - 1, (code.height - side) // 2 - 1
    canvas.fill(Region(code.x + free[0], code.y + free[1], side + 2, side + 2), look.failed)
    _draw_cross(canvas, code, look.page.paper)


def _write_sign(canvas: Canvas, place: Region, sign: str, ink: Color) -> None:
    x = place.x + (place.width - 1) // 2
    canvas.write(x, _middle_line(place), sign, ink, bold=True)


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
    thick = max(2, side // 6)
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


def _names(papers: Sequence[TestedPaper], room: int) -> list[str]:
    """What stands below each paper after its sign: the longest words that fit below every one."""

    names = [_names_of(paper) for paper in papers]
    for wording in zip(*names, strict=True):
        if max(map(cell_len, wording)) + 2 <= room:
            return list(wording)
    return [""] * len(papers)


def _names_of(paper: TestedPaper) -> tuple[str, str, str, str]:
    """Four ways to name a paper, the longest first."""

    if paper.fault == "damaged":
        return "Damaged shard", "Damaged shard", "Damaged", ""
    if paper.fault == "another":
        return "From another backup", "Another backup", "Other", ""
    short, number = f"{_WHAT[paper.kind]} {paper.number}", str(paper.number)
    whole = f"{short} of {paper.total}"
    if paper.good:
        return whole, whole, short, number
    return f"{whole}, {len(paper.read)} of {paper.codes} codes", whole, short, number


def _in_view(papers: Sequence[ShownPaper], room: int) -> Sequence[ShownPaper]:
    """Those that there is room for. The ones that need attention are never left out first."""

    if len(papers) <= room:
        return papers
    order = sorted(range(len(papers)), key=lambda index: papers[index].paper.good)
    return [papers[index] for index in sorted(order[:room])]


__all__ = ["ScanFacts", "ScanPicture", "ShownPaper"]
