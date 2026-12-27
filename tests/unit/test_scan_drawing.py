"""The scan that is tested, read from the cells it draws."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace

import pytest
from textual.geometry import Region

from ethernity.app.desk.scan_picture import ScanFacts, ScanPicture, ShownPaper
from ethernity.render.types import ShardPosition
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.page_test import TestedPaper as Paper
from tests.support.desk_run import HeldClock
from tests.support.press_drawing import (
    HIGH,
    LARGE,
    LONG,
    SIZES,
    SMALL,
    USUAL,
    Cells,
    draw,
    halves_in,
    hex_of,
    letters_in,
    on_screen,
    places_of,
    text_of,
    words_of,
)

HUGE = (245, 83)
ROOMS = [*SIZES, HUGE]
TINY = [(1, 1), (2, 2), (3, 1), (5, 3), (12, 4)]
Look = Callable[[ScanPicture, HeldClock], Awaitable[None]]


def page(
    number: int, total: int, missing: Iterable[int] = (), *, design: str = "archive"
) -> ShownPaper:
    """A page of a backup of so many pages, and the places of its codes that were not read."""

    # More than fit, so that every page is full.
    codes = 20 * total
    printed = page_sketch(
        design, "A4", PrintedDocument("backup", made_by="backup", codes=codes), number, total
    )
    here = len(printed.codes)
    read = frozenset(range(here)) - frozenset(missing)
    paper = Paper("backup", number, total, here, read, codes_in_all=codes)
    return ShownPaper(paper, printed)


def sheet(number: int) -> ShownPaper:
    place = ShardPosition(index=number, total=3, threshold=2)
    printed = page_sketch("archive", "A4", PrintedDocument("sheet", "backup", sheet=place), 1, 1)
    return ShownPaper(Paper("sheet", number, 3, 1, frozenset((0,))), printed)


def damaged() -> ShownPaper:
    return ShownPaper(Paper("sheet", fault="damaged"), sheet(1).page)


ANOTHER = ShownPaper(Paper("backup", codes=4, fault="another"), None)
FOUND = [
    pytest.param((page(2, 3),), id="a good page"),
    pytest.param((page(2, 3, [4]),), id="a page without a code"),
    pytest.param((sheet(1), damaged(), ANOTHER), id="one of each kind"),
    pytest.param(tuple(page(at, 120) for at in range(1, 121)), id="many"),
]


def found(*papers: ShownPaper) -> ScanFacts:
    return ScanFacts(papers=papers, over=True)


def with_scan(look: Look, *, animations: bool = True) -> None:
    async def run() -> None:
        clock = HeldClock()
        picture = ScanPicture(clock)
        async with on_screen(picture, animations=animations):
            await look(picture, clock)

    asyncio.run(run())


@dataclass(frozen=True)
class _Seen:
    cells: Cells
    green: str
    red: str
    light: str
    paper: str
    ground: str

    @classmethod
    def of(cls, picture: ScanPicture, size: tuple[int, int]) -> _Seen:
        look = picture.wall_look()
        page = look.page
        colours = look.checked, look.failed, look.making, page.paper, page.ground
        return cls(draw(picture, size), *map(hex_of, colours))

    @property
    def words(self) -> str:
        return words_of(self.cells)

    @property
    def colours(self) -> set[str]:
        return {half for row in self.cells for cell in row for half in (cell.upper, cell.lower)}

    def is_cross(self, place: Region) -> bool:
        """Whether a red place has a cross on it: a letter, or a drawn one in the paper's colour."""
        return "×" in letters_in(self.cells, place) or self.paper in halves_in(self.cells, place)

    @property
    def red_places(self) -> list[Region]:
        return places_of(self.cells, self.red.__eq__)

    @property
    def sheets(self) -> list[Region]:
        """Every paper, in cells across and half lines down."""
        return places_of(self.cells, self.ground.__ne__)

    def codes_on(self, paper: Region) -> list[Region]:
        """The codes that were read, from the corner of the paper. A green band is not one."""

        green = inside(places_of(self.cells, is_green), paper)
        return [place for place in green if place.width < paper.width]

    @property
    def papers(self) -> Region:
        """The place of everything that is not the ground, in cells."""
        used = [
            (x, y)
            for y, row in enumerate(self.cells)
            for x, cell in enumerate(row)
            if {cell.upper, cell.lower} != {self.ground}
        ]
        xs, ys = zip(*used, strict=True)
        return Region.from_corners(min(xs), min(ys), max(xs) + 1, max(ys) + 1)

    def label(self, words: str) -> int:
        """The line with these words."""
        return next(y for y, row in enumerate(self.cells) if words in text_of(row))


def still(facts: ScanFacts, size: tuple[int, int] = USUAL) -> _Seen:
    """The picture with animations off."""
    return stills([(facts, size)])[0]


def stills(cases: Iterable[tuple[ScanFacts, tuple[int, int]]]) -> list[_Seen]:
    """The same for many pictures, without a new app for each."""

    seen: list[_Seen] = []

    async def look(picture: ScanPicture, _: HeldClock) -> None:
        for facts, size in cases:
            picture.facts = facts
            seen.append(_Seen.of(picture, size))

    with_scan(look, animations=False)
    return seen


def is_green(colour: str) -> bool:
    return redness(colour) < -24


def redness(colour: str) -> int:
    """How much more red than green it is."""
    return int(colour[1:3], 16) - int(colour[3:5], 16)


def inside(places: Iterable[Region], paper: Region) -> list[Region]:
    return [place.translate(-paper.offset) for place in places if paper.contains_region(place)]


def green_and_red(seen: _Seen) -> tuple[int, int]:
    """How many half cells are more green than red, and the other way round."""

    green = red = 0
    for row in seen.cells:
        for cell in row:
            for half in (cell.upper, cell.lower):
                r, g, b = (int(half[at : at + 2], 16) for at in (1, 3, 5))
                green += g > r + 24
                red += r > g + 24 and r > b
    return green, red


@pytest.mark.parametrize("size", SIZES)
def test_every_code_that_was_read_is_green(size: tuple[int, int]) -> None:
    seen = still(found(page(2, 3)), size)
    green, red = green_and_red(seen)
    assert green > 100 and red == 0
    assert seen.red_places == [] and "×" not in seen.words
    assert "✓ Page 2 of 3" in seen.words


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("missing", [(0,), (4, 7), (0, 3, 6, 8)])
def test_a_code_that_was_not_read_is_red_with_a_cross(
    size: tuple[int, int], missing: tuple[int, ...]
) -> None:
    shown = page(2, 3, missing)
    seen = still(found(shown), size)
    green, red = green_and_red(seen)
    assert green > red > 0 or len(missing) > 3
    crosses = [place for place in seen.red_places if seen.is_cross(place)]
    assert len(crosses) == len(seen.red_places) == len(missing)
    assert text_of(seen.cells[seen.label("Page 2 of 3")]).count("×") == 1
    assert f"× Page 2 of 3, {shown.paper.codes - len(missing)} of {shown.paper.codes}" in seen.words


def test_a_picture_with_fewer_codes_than_the_page_shows_no_code_as_another() -> None:
    shown = page(2, 3, [0])
    more = replace(shown.paper, codes=shown.paper.codes + 5)
    seen = still(found(ShownPaper(more, shown.page)))
    assert green_and_red(seen)[0] == 0
    assert "× Page 2 of 3" in seen.words


def test_a_paper_that_nobody_can_draw_has_its_words_and_a_cross() -> None:
    seen = still(found(ANOTHER))
    assert "× From another backup" in seen.words
    assert seen.red in seen.colours
    assert green_and_red(seen)[0] == 0
    assert "× Damaged shard" in still(found(damaged())).words


def test_without_a_paper_it_says_why() -> None:
    seen = still(ScanFacts(over=True, problem="No codes found"))
    assert "× No codes found" in seen.words
    assert seen.red in seen.colours


@pytest.mark.parametrize("size", ROOMS)
@pytest.mark.parametrize("count", [2, 5, 12, 37, 120])
def test_all_pages_of_a_scan_are_shown_and_a_bad_one_has_its_number(
    size: tuple[int, int], count: int
) -> None:
    papers = [page(at, count, [1] if at == 2 else ()) for at in range(1, count + 1)]
    seen = still(found(*papers), size)
    assert "more page" not in seen.words
    assert "2" in seen.words
    green, red = green_and_red(seen)
    assert green > red > 0


# The first page of sentinel has no room for its codes here, and the second one has.
_MIXED = [(SMALL, 12), (SMALL, 18), (USUAL, 16), (HIGH, 30), (LARGE, 50), (LARGE, 70)]


@pytest.mark.parametrize("size, count", _MIXED)
def test_the_first_page_of_sentinel_can_need_more_room(size: tuple[int, int], count: int) -> None:
    """The test after this one says nothing without it."""

    alone = [still(found(*[page(at, count, design="sentinel")] * count), size) for at in (1, 2)]
    has_codes = [len(seen.codes_on(seen.sheets[0])) > 1 for seen in alone]
    assert has_codes == [False, True]


@pytest.mark.parametrize("design", ["archive", "forge", "ledger", "maritime", "sentinel"])
def test_the_papers_of_one_scan_are_all_drawn_in_one_way(design: str) -> None:
    """In sentinel the first page has codes of two sizes, which need more room than the others.

    Papers without room for their codes have a tick in their middle, and then all have one.
    """

    for size, count in [
        *((size, 40) for size in SIZES),
        *((size, count) for size, count in _MIXED if design == "sentinel"),
    ]:
        papers = [page(at, count, design=design) for at in range(1, count + 1)]
        seen = still(found(*papers), size)
        ticks = [cell for row in seen.cells for cell in row if cell.letter == "✓"]
        assert sum(cell.upper != seen.ground for cell in ticks) in (0, count)


@pytest.mark.parametrize("design", ["archive", "forge", "ledger", "maritime", "sentinel"])
def test_the_codes_of_small_papers_fill_them(design: str) -> None:
    """They are in the middle, reach far down, and are never smaller on a larger paper."""

    sides: dict[int, set[int]] = {}
    # The first and the last page of a backup can look different.
    shown = page(2, 9, design=design)
    assert shown.page is not None
    counts = (4, 7, 9, 14, 20, 30, 45, 60, 80)
    for seen in stills((found(*[shown] * count), size) for size in ROOMS for count in counts):
        paper = seen.sheets[0]
        codes = seen.codes_on(paper)
        if paper.width > 21 or len(codes) < 2:
            # Large ones are drawn as they are printed. The smallest have no room for codes.
            continue
        assert len(codes) == len(shown.page.codes)
        assert len({code.size for code in codes}) == 1
        free = min(code.x for code in codes), paper.width - max(code.right for code in codes)
        assert abs(free[0] - free[1]) <= 1
        assert max(code.bottom for code in codes) >= 0.7 * paper.height
        sides.setdefault(paper.width, set()).add(codes[0].width)
    widths = sorted(sides)
    assert len(widths) > 3
    assert all(len(side) == 1 for side in sides.values())
    in_order = [min(sides[width]) for width in widths]
    assert in_order == sorted(in_order)
    # Larger papers don't just have more free room around the same dots.
    assert in_order[-1] > in_order[0]


def test_codes_of_two_sizes_are_small_where_they_are_printed() -> None:
    shown = page(1, 9, design="sentinel")
    assert shown.page is not None
    printed = shown.page.codes
    assert len({round(code.width, 2) for code in printed}) == 2
    in_order = sorted(printed, key=lambda code: (round(code.y, 2), code.x))
    checked = 0
    for seen in stills((found(*[shown] * n), size) for size in ROOMS for n in (4, 9, 20, 40)):
        paper = seen.sheets[0]
        codes = seen.codes_on(paper)
        if paper.width > 21 or len(codes) < 2:
            continue
        checked += 1
        for place, code in zip(codes, in_order, strict=True):
            assert abs(place.x - code.x * paper.width) <= 1
            assert abs(place.y - code.y * paper.height) <= 1
            assert abs(place.width - code.width * paper.width) <= 1
    assert checked > 5


@pytest.mark.parametrize("size", ROOMS)
@pytest.mark.parametrize("count", [2, 5, 9, 12, 20, 37, 60, 120])
def test_a_bad_paper_among_others_shows_where_a_code_is_missing(
    size: tuple[int, int], count: int
) -> None:
    """In colour where that is all there is room for. Never with a cross that is a blot."""

    papers = [page(at, count, [4] if at == 2 else (), design="forge") for at in range(1, count + 1)]
    seen = still(found(*papers), size)
    bad, good = seen.sheets[1], [*seen.sheets[:1], *seen.sheets[2:]]
    assert all("×" not in letters_in(seen.cells, paper) for paper in good)
    codes = seen.codes_on(bad)
    if bad.width > 21:
        (red,) = seen.red_places
        assert bad.contains_region(red) and seen.is_cross(red)
        return
    if not codes:
        # The whole paper is red then, with the sign where a good one has its tick.
        lines = [letters_in(seen.cells, paper) for paper in seen.sheets[:2]]
        assert lines[0].replace("✓", "×") == lines[1] and lines[1].strip() == "×"
        return
    assert len(codes) == 8
    red = max(map(redness, halves_in(seen.cells, bad)))
    (missing,) = inside(places_of(seen.cells, lambda colour: redness(colour) > 0.8 * red), bad)
    assert missing.size == codes[0].size
    # The paper is red too, but far less so.
    assert red > 2 * redness(halves_in(seen.cells, bad)[0])
    # A sign needs room around it.
    assert ("×" in letters_in(seen.cells, bad)) == (missing.width >= 5)


def test_the_cross_on_a_code_grows_with_the_code() -> None:
    parts = []
    for size in (SMALL, USUAL, LARGE, HUGE):
        seen = still(found(page(2, 9, [4], design="forge")), size)
        paper = seen.sheets[0]
        (cross,) = seen.red_places
        printed = page(2, 9, design="forge").page
        assert printed is not None
        width = printed.codes[4].width * paper.width
        parts.append(cross.width / width)
        middle = (printed.codes[4].x + printed.codes[4].width / 2) * paper.width
        assert abs(cross.x + cross.width / 2 - paper.x - middle) <= 1.5
    assert min(parts) > 0.3 and max(parts) < 0.8


def test_a_tick_is_in_the_middle_of_a_paper_without_codes() -> None:
    """A paper of four cells has no middle, and one of three would be far smaller."""

    widths = set()
    counts = (14, 20, 30, 40, 60, 90, 120)
    for seen in stills((found(*[page(2, 9)] * n), size) for size in SIZES for n in counts):
        for paper in seen.sheets:
            lines = letters_in(seen.cells, paper)
            if paper.width != 4 and "✓" in lines:
                widths.add(paper.width)
                assert lines.index("✓") % paper.width == (paper.width - 1) / 2
    assert len(widths) > 2


def test_with_too_many_pages_the_bad_ones_stay_and_the_rest_is_counted() -> None:
    papers = [page(at, 900, [1] if at in (3, 899) else ()) for at in range(1, 901)]
    seen = still(found(*papers), SMALL)
    assert "3" in seen.words and "899" in seen.words
    assert "more pages" in text_of(seen.cells[-1])


def test_names_beside_each_other_are_worded_alike_and_kept_apart() -> None:
    papers = [*(page(at, 9, [1] if at == 4 else ()) for at in range(1, 10)), *map(sheet, (1, 2, 3))]
    for size in ROOMS:
        seen = still(found(*papers), size)
        rows = [text_of(row) for row in seen.cells if "✓" in text_of(row) or "×" in text_of(row)]
        named = [row for row in rows if "Page" in row]
        for row in named:
            assert ("of 9" in row) == ("of 9" in named[0])
        for row in rows:
            for sign in "✓×":
                before = row.replace(sign, "|").split("|")[:-1]
                assert all(
                    part == "" or part.endswith("  ") or set(part) == {" "} for part in before
                )


def test_a_page_grows_with_the_room() -> None:
    heights = [still(found(page(2, 3)), size).papers.height for size in (SMALL, LARGE, HUGE)]
    assert heights == sorted(set(heights))
    for size, height in zip((SMALL, LARGE, HUGE), heights, strict=True):
        assert 0.6 * size[1] < height <= size[1]
    assert still(found(page(2, 3)), HIGH).papers.width > 0.8 * HIGH[0]


@pytest.mark.parametrize("size", TINY)
@pytest.mark.parametrize("papers", FOUND)
def test_it_draws_in_the_smallest_room(size: tuple[int, int], papers: tuple[ShownPaper]) -> None:
    for facts in (
        found(*papers),
        ScanFacts(reading=True),
        ScanFacts(over=True, problem="No codes found"),
        ScanFacts(example=papers[0].page),
    ):
        still(facts, size)


# What moves


def test_the_light_runs_over_a_blank_paper_while_the_scan_is_read() -> None:
    example = page(1, 3).page
    assert example is not None

    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(example=example)
        assert not picture.is_moving()
        printed = _Seen.of(picture, USUAL)
        picture.facts = ScanFacts(example=example, reading=True)
        moments = []
        for _ in range(4):
            clock.now += 0.2
            assert picture.is_moving()
            moments.append(_Seen.of(picture, USUAL).cells)
        assert all(moment != other for moment, other in zip(moments, moments[1:], strict=False))
        # Nobody knows yet which page this is.
        assert "MAIN" in printed.words
        assert "MAIN" not in words_of(moments[0])

    with_scan(look)


@pytest.mark.parametrize("papers", FOUND)
def test_the_codes_turn_one_after_the_other_and_then_nothing_moves(
    papers: tuple[ShownPaper],
) -> None:
    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        clock.now += LONG
        picture.facts = found(*papers)
        start = _Seen.of(picture, USUAL)
        assert green_and_red(start) == (0, 0)
        letters = [cell for row in start.cells for cell in row if cell.letter.strip()]
        assert all(cell.ink == cell.upper for cell in letters)
        coloured = [0]
        for _ in range(60):
            assert picture.is_moving()
            clock.now += 0.025
            coloured.append(sum(green_and_red(_Seen.of(picture, USUAL))))
            if not picture.is_moving():
                break
        # Nothing may be left to do when the picture says that it has ended.
        end = _Seen.of(picture, USUAL)
        assert not picture.is_moving()
        clock.now += LONG
        assert _Seen.of(picture, USUAL) == end
        # More and more of it has its colour, not all of it at once.
        assert coloured == sorted(coloured)
        # Only a page alone is large enough that its codes are seen here.
        moments = len(set(coloured))
        assert moments > (5 if len(papers) == 1 else 1)

    with_scan(look)
    assert still(found(*papers)).words.strip()


def test_with_animations_off_the_end_is_there_at_once() -> None:
    papers = (page(1, 2), page(2, 2, [1]))
    ends = []

    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = found(*papers)
        clock.now += LONG
        ends.append(_Seen.of(picture, USUAL))

    with_scan(look)
    assert still(found(*papers)) == ends[0]


def test_with_animations_off_the_light_stands_still() -> None:
    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        first = _Seen.of(picture, USUAL)
        clock.now += 0.4
        assert _Seen.of(picture, USUAL) == first
        assert first.light in first.colours or len(first.colours) > 3
        assert not picture.is_moving()

    with_scan(look, animations=False)


def test_the_paper_of_a_test_that_was_stopped_has_no_light() -> None:
    async def look(picture: ScanPicture, _: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        picture.facts = ScanFacts(over=True)
        assert not picture.is_moving()
        assert len(_Seen.of(picture, USUAL).colours) == 2

    with_scan(look)
