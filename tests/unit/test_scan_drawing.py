"""The scan that is tested, read from the cells it draws."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Literal

import pytest
from textual.geometry import Region

from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture, ShownPaper
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import TestedPaper as Paper
from ethernity.render.types import ShardPosition
from tests.support.cells import (
    EVERY_ROOM,
    HIGH_ROOM,
    LARGE_ROOM,
    LONG,
    SMALL_ROOM,
    USUAL_ROOM,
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
from tests.support.runs import HeldClock
from tests.support.samples import DESIGNS, size_id

pytestmark = pytest.mark.slow

HUGE = (245, 83)
ROOMS = [*EVERY_ROOM, HUGE]
TINY = [(1, 1), (2, 2), (3, 1), (5, 3), (12, 4)]
Look = Callable[[ScanPicture, HeldClock], Awaitable[None]]


def page(
    number: int,
    total: int,
    missing: Iterable[int] = (),
    *,
    design: str = "archive",
    codes: int | None = None,
) -> ShownPaper:
    """A page of a backup of so many pages, and the places of its codes that were not read.

    Every page is full, unless ``codes`` says how many the backup has.
    """

    def sketch(codes: int | None) -> PageSketch:
        document = PrintedDocument("backup", made_by="backup", codes=codes)
        return page_sketch(design, "A4", document, number, total)

    printed = sketch(codes)
    here = len(printed.codes)
    read = frozenset(range(here)) - frozenset(missing)
    paper = Paper("backup", number, total, here, read, codes_in_all=codes)
    return ShownPaper(paper, printed, sketch(None))


def scan(count: int, *, design: str, last: int | None = None) -> list[ShownPaper]:
    """All pages of a backup. The last one has all codes that fit, or so many."""

    first, usual = (len(shown.printed_codes.codes) for shown in _full(design))
    codes = None if last is None else first + (count - 2) * usual + last
    return [page(at, count, design=design, codes=codes) for at in range(1, count + 1)]


def _full(design: str) -> Iterator[ShownPaper]:
    """The first page, which can look different, and any other."""
    return (page(at, 2, design=design) for at in (1, 2))


def sheet(
    number: int, *, design: str = "archive", kind: Literal["sheet", "signing_sheet"] = "sheet"
) -> ShownPaper:
    place = ShardPosition(index=number, total=3, threshold=2)
    printed = page_sketch(design, "A4", PrintedDocument(kind, "backup", sheet=place), 1, 1)
    return ShownPaper(Paper(kind, number, 3, 1, frozenset((0,))), printed)


def damaged() -> ShownPaper:
    return ShownPaper(Paper("sheet", fault="damaged"), sheet(1).page)


ANOTHER = ShownPaper(Paper("backup", codes=4, fault="another"), None)
FOUND = {
    "a good page": (page(2, 3),),
    "a page without a code": (page(2, 3, [4]),),
    "one of each kind": (sheet(1), damaged(), ANOTHER),
    "many": tuple(page(at, 120) for at in range(1, 121)),
}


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
    ink: str

    @classmethod
    def of(cls, picture: ScanPicture, size: tuple[int, int]) -> _Seen:
        look = picture.wall_look()
        page = look.page
        colours = look.checked, look.failed, look.making, page.paper, page.ground, page.ink
        return cls(draw(picture, size), *map(hex_of, colours))

    @property
    def words(self) -> str:
        return words_of(self.cells)

    @property
    def colours(self) -> set[str]:
        return {half for row in self.cells for cell in row for half in (cell.upper, cell.lower)}

    def cross_on(self, code: Region) -> Region | None:
        """The cross that is drawn on a red code, in the colour of the paper."""

        dots = places_of(self.cells, self.paper.__eq__)
        on_code = [place for place in dots if code.contains_region(place)]
        return Region.from_union(on_code) if on_code else None

    def mark_on(self, paper: Region) -> Region | None:
        """The tick or the cross of a whole paper: a letter, or one that is drawn."""

        at = [
            (x, 2 * y + half)
            for y in range(paper.y // 2, (paper.bottom + 1) // 2)
            for x in range(paper.x, paper.right)
            for half in (0, 1)
            if self._is_marked(x, y, half)
        ]
        if not at:
            return None
        xs, ys = zip(*at, strict=True)
        corners = min(xs), min(ys), max(xs) + 1, max(ys) + 1
        return Region.from_corners(*corners).translate(-paper.offset)

    def _is_marked(self, x: int, y: int, half: int) -> bool:
        cell = self.cells[y][x]
        return cell.letter in ("✓", "×") or (cell.lower if half else cell.upper) in (
            self.ink,
            self.red,
        )

    @property
    def red_places(self) -> list[Region]:
        """The codes that were not read. A paper with one is red too, but far less so."""

        least = 0.7 * redness(self.red)
        return places_of(self.cells, lambda colour: redness(colour) > least)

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


def still(facts: ScanFacts, size: tuple[int, int] = USUAL_ROOM) -> _Seen:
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


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
def test_every_code_that_was_read_is_green(size: tuple[int, int]) -> None:
    seen = still(found(page(2, 3)), size)
    green, red = green_and_red(seen)
    assert green > 100 and red == 0
    assert seen.red_places == [] and "×" not in seen.words
    assert "✓ Page 2 of 3" in seen.words


@pytest.mark.parametrize("size", EVERY_ROOM, ids=size_id)
@pytest.mark.parametrize("missing", [(0,), (4, 7), (0, 3, 6, 8)])
def test_a_code_that_was_not_read_is_red_with_a_cross(
    size: tuple[int, int], missing: tuple[int, ...]
) -> None:
    shown = page(2, 3, missing)
    seen = still(found(shown), size)
    green, red = green_and_red(seen)
    assert green > red > 0 or len(missing) > 3
    crosses = [place for place in seen.red_places if seen.cross_on(place) is not None]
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


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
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


# On the widest papers that fit here, the codes of some page would touch. On slightly narrower ones
# all have room.
_NARROW = {
    "sentinel": [
        (SMALL_ROOM, 12),
        (SMALL_ROOM, 18),
        (USUAL_ROOM, 16),
        (HIGH_ROOM, 30),
        (LARGE_ROOM, 50),
        (LARGE_ROOM, 70),
    ],
    "archive": [
        (SMALL_ROOM, 19),
        (SMALL_ROOM, 21),
        (USUAL_ROOM, 24),
        (HIGH_ROOM, 37),
        (LARGE_ROOM, 90),
    ],
}


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("last", [None, 1, 2])
def test_every_paper_of_a_scan_shows_its_codes(design: str, last: int | None) -> None:
    """The first page of sentinel has codes of two sizes, which need more room than the others."""

    counts = [(size, count) for size in EVERY_ROOM for count in (3, 5, 9, 11, 14)]
    counts += _NARROW["sentinel" if design == "sentinel" else "archive"]
    cases = [(scan(count, design=design, last=last), size) for size, count in counts]
    for (papers, _), seen in zip(
        cases, stills((found(*papers), size) for papers, size in cases), strict=True
    ):
        assert len(seen.sheets) == len(papers)
        if seen.sheets[0].width > 21:
            # They are drawn as they are printed.
            continue
        for shown, paper in zip(papers, seen.sheets, strict=True):
            assert len(seen.codes_on(paper)) == shown.paper.codes
            assert seen.mark_on(paper) is None


def test_a_code_that_is_missing_is_seen_where_it_was_not_seen_before() -> None:
    for design, cases in _NARROW.items():
        for size, count in cases:
            papers = scan(count, design=design)
            papers[1] = page(2, count, [4], design=design)
            seen = still(found(*papers), size)
            bad, good = seen.sheets[1], seen.sheets[2]
            missing = set(seen.codes_on(good)) - set(seen.codes_on(bad))
            assert len(missing) == 1
            assert len(seen.codes_on(good)) == papers[2].paper.codes


def test_only_a_page_without_room_has_a_plain_mark() -> None:
    """The others keep their codes. No design has such a page today."""

    papers = [page(at, 9, design="forge") for at in range(1, 10)]
    crowded = papers[4].page
    assert isinstance(crowded, PageSketch)
    tiny = tuple(
        replace(
            crowded.codes[0], x=0.05 + 0.09 * column, y=0.2 + 0.07 * row, width=0.05, height=0.05
        )
        for row in range(10)
        for column in range(10)
    )
    crowded = replace(crowded, codes=tiny)
    papers[4] = ShownPaper(
        Paper("backup", 5, 9, 100, frozenset(range(100)), codes_in_all=172), crowded
    )
    seen = still(found(*papers), SMALL_ROOM)
    for number, paper in enumerate(seen.sheets, 1):
        assert len(seen.codes_on(paper)) == (0 if number == 5 else 9)
        assert (seen.mark_on(paper) is not None) == (number == 5)


@pytest.mark.parametrize("design", DESIGNS)
def test_papers_without_room_for_codes_all_have_a_tick(design: str) -> None:
    for size in EVERY_ROOM:
        papers = scan(120, design=design)
        seen = still(found(*papers), size)
        if len(seen.codes_on(seen.sheets[1])) > 1:
            continue
        assert all(seen.mark_on(paper) is not None for paper in seen.sheets)
        assert seen.sheets[0].width < 7


# A paper alone in a room that is so narrow is as wide as the room, or slightly narrower.
_WIDTHS = range(4, 22)


@pytest.mark.parametrize("design", DESIGNS)
def test_squares_are_in_the_middle_of_a_paper_of_any_width(design: str) -> None:
    for at in (1, 2):
        shown = page(at, 9, design=design)
        rooms = [(width, 40) for width in _WIDTHS]
        for size, seen in zip(rooms, stills((found(shown), size) for size in rooms), strict=True):
            (paper,) = seen.sheets
            assert size[0] - 2 <= paper.width <= size[0]
            codes = seen.codes_on(paper)
            assert (len(codes) == shown.paper.codes) == (paper.width >= 7)
            if not codes:
                mark = seen.mark_on(paper)
                assert mark is not None and mark.x == paper.width - mark.right
                continue
            assert paper.width > size[0] - 2 or design == "sentinel"
            # The first page of sentinel has one large code more, where it is printed.
            side = min(code.width for code in codes)
            usual = [code for code in codes if code.width == side]
            assert min(code.x for code in usual) == paper.width - max(c.right for c in usual)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("kind", ["sheet", "signing_sheet"])
def test_the_square_of_a_shard_is_where_it_is_printed(
    design: str, kind: Literal["sheet", "signing_sheet"]
) -> None:
    shown = sheet(1, design=design, kind=kind)
    assert shown.page is not None
    (printed,) = shown.page.codes
    middle = printed.x + printed.width / 2
    for seen in stills((found(shown), (width, 40)) for width in _WIDTHS):
        (paper,) = seen.sheets
        codes = seen.codes_on(paper)
        if not codes:
            mark = seen.mark_on(paper)
            assert mark is not None and mark.x == paper.width - mark.right
        elif abs(middle - 0.5) < 0.02:
            assert codes[0].x == paper.width - codes[0].right
        else:
            assert abs(codes[0].x + codes[0].width / 2 - middle * paper.width) <= 1


def test_a_shard_does_not_push_the_codes_of_the_pages_out_of_the_middle() -> None:
    for size in EVERY_ROOM:
        for count in (3, 5, 8):
            papers = [*(page(at, count, design="forge") for at in range(1, count + 1)), sheet(1)]
            seen = still(found(*papers), size)
            paper = seen.sheets[0]
            codes = seen.codes_on(paper)
            if paper.width < 22:
                assert min(c.x for c in codes) == paper.width - max(c.right for c in codes)


def test_a_shard_has_no_part_in_whether_the_pages_have_room_for_codes() -> None:
    """Where they have none, it has a plain mark like theirs, and no paper is cut for it."""

    for design in DESIGNS:
        with_shard = [*scan(60, design=design), sheet(1, design=design)]
        pages = with_shard[:-1] + [page(2, 60, design=design)]
        seen, without = stills((found(*some), USUAL_ROOM) for some in (with_shard, pages))
        assert seen.sheets[0].width < 7, design
        assert not any(seen.codes_on(paper) for paper in seen.sheets), design
        assert seen.sheets == without.sheets, design


@pytest.mark.parametrize("design", DESIGNS)
def test_the_codes_of_the_last_page_are_in_the_columns_of_the_others(design: str) -> None:
    for size, count in ((SMALL_ROOM, 5), (USUAL_ROOM, 5), (USUAL_ROOM, 9), (LARGE_ROOM, 14)):
        usual = len(page(2, count, design=design).paper.read)
        cases = [scan(count, design=design, last=last) for last in range(1, usual)]
        pictures = stills((found(*papers), size) for papers in cases)
        for last, (papers, seen) in enumerate(zip(cases, pictures, strict=True), start=1):
            if seen.sheets[0].width > 21:
                continue
            codes, full = (seen.codes_on(paper) for paper in (seen.sheets[-1], seen.sheets[1]))
            assert len(codes) == last and set(codes) <= set(full)
            # The first one is in the column that it is printed in.
            printed = papers[-1].printed_codes
            assert printed is not None
            columns = sorted({code.x for code in full})
            at = min(code.x + code.width / 2 for code in printed.codes)
            assert min(code.x for code in codes) == columns[min(int(3 * at), 2)]


@pytest.mark.parametrize("design", DESIGNS)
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
        assert free[0] == free[1] >= 1
        # The squares of three rows end higher than those of four.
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
    large = max(printed, key=lambda code: code.width)
    for seen in stills((found(*[shown] * n), size) for size in ROOMS for n in (4, 9, 20, 40)):
        paper = seen.sheets[0]
        codes = seen.codes_on(paper)
        if paper.width > 21 or len(codes) < 2:
            continue
        checked += 1
        for place, code in zip(codes, in_order, strict=True):
            # The three small ones stand as far apart as those of every other page.
            assert abs(place.x + place.width / 2 - (code.x + code.width / 2) * paper.width) <= 1.5
            assert abs(place.y - code.y * paper.height) <= 1
            assert abs(place.width - code.width * paper.width) < 1.5
            assert (place.width == max(codes, key=lambda one: one.width).width) == (code == large)
    assert checked > 5


@pytest.mark.parametrize("size", ROOMS, ids=size_id)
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
    if not codes:
        # The whole paper is red then, with the sign where a good one has its tick.
        marks = [seen.mark_on(paper) for paper in seen.sheets[:2]]
        assert marks[0] is not None and marks[0] == marks[1]
        assert letters_in(seen.cells, bad).strip() == "×"
        assert (
            redness(halves_in(seen.cells, bad)[0]) > 24 > redness(halves_in(seen.cells, good[0])[0])
        )
        return
    (red,) = seen.red_places
    assert bad.contains_region(red)
    assert (seen.cross_on(red) is not None) == (red.width >= 5)
    if bad.width < 22:
        assert len(codes) == 8 and red.size == codes[0].size
        # The paper is red too.
        assert redness(halves_in(seen.cells, bad)[0]) > 24


@pytest.mark.parametrize("design", DESIGNS)
def test_every_missing_code_that_is_large_enough_has_the_same_kind_of_cross(design: str) -> None:
    """A code of six cells has it as one of five has. It never is a letter, or as large as all."""

    sides = set()
    bad = page(2, 9, [4], design=design)
    cases = [(found(*[bad] * count), size) for size in ROOMS for count in range(1, 15)]
    for seen in stills(cases):
        for code in seen.red_places:
            cross = seen.cross_on(code)
            assert "×" not in letters_in(seen.cells, code)
            assert (cross is not None) == (code.width >= 5)
            if cross is None:
                continue
            sides.add(code.width)
            assert 0.4 * code.width <= cross.width < code.width
            assert cross.width == cross.height
            # It is in the middle.
            assert cross.x - code.x == code.right - cross.right
            assert abs((cross.y - code.y) - (code.bottom - cross.bottom)) <= 1
    assert {6, 7} & sides and max(sides) > 10


def test_a_mark_is_in_the_middle_of_a_paper_without_codes() -> None:
    """It is a letter, and only an odd number of cells has a middle one. So no paper has four."""

    widths = set()
    counts = (22, 30, 40, 60, 70, 90, 120, 150, 250)
    good, bad = page(2, 9), page(2, 9, range(12))
    papers = [[good] * count + [bad] for count in counts]
    for seen in stills((found(*some), size) for size in ROOMS for some in papers):
        if seen.codes_on(seen.sheets[0]):
            continue
        for paper in (seen.sheets[0], seen.sheets[-1]):
            mark = seen.mark_on(paper)
            assert mark is not None and mark.width == 1
            assert mark.x == paper.width - mark.right
            assert abs(mark.y + mark.bottom - paper.height) <= 2
            widths.add(paper.width)
    assert widths == {3, 5}


def test_a_paper_that_nobody_can_draw_has_its_mark_in_the_middle_too() -> None:
    unknown = replace(ANOTHER, paper=Paper("backup", 1, 9, 9, frozenset(range(9))))
    for shown in (ANOTHER, unknown):
        for seen in stills((found(shown), (width, 60)) for width in range(4, 40)):
            (paper,) = seen.sheets[:1]
            mark = seen.mark_on(paper)
            assert mark is not None and mark.x == paper.width - mark.right
            assert paper.width % 2 == 1


@pytest.mark.parametrize("design", DESIGNS)
def test_a_printed_last_page_has_its_codes_where_a_full_one_has_them(design: str) -> None:
    """The largest papers are drawn as they are printed, and with one code that could be larger."""

    usual = page(2, 3, design=design)
    first = page(1, 3, design=design).paper.codes
    rooms = [(width, 50) for width in range(22, 64)]
    whole = stills((found(usual), size) for size in rooms)
    for last in (1, 2, 5):
        shown = page(2, 2, design=design, codes=first + last)
        assert shown.paper.codes == last
        for seen, full in zip(stills((found(shown), size) for size in rooms), whole, strict=True):
            (paper,), (other,) = seen.sheets, full.sheets
            assert paper == other and paper.width > 21
            # Small green parts belong to the print.
            codes, others = (
                {code for code in one.codes_on(at) if min(code.size) > 2}
                for one, at in ((seen, paper), (full, other))
            )
            assert len(codes) == last and codes <= others


def test_with_too_many_pages_the_bad_ones_stay_and_the_rest_is_counted() -> None:
    papers = [page(at, 900, [1] if at in (3, 899) else ()) for at in range(1, 901)]
    seen = still(found(*papers), SMALL_ROOM)
    assert "3" in seen.words and "899" in seen.words
    rest = text_of(seen.cells[-1])
    assert "more pages" in rest and "good" not in rest


@pytest.mark.parametrize(
    "good, words",
    [(0, "more pages, not good yet"), (100, r"more pages, {} not good yet"), (850, "more pages")],
)
def test_the_pages_without_room_are_told_to_be_bad_too(good: int, words: str) -> None:
    papers = [page(at, 900, () if at <= good else [1]) for at in range(1, 901)]
    seen = still(found(*papers), SMALL_ROOM)
    shown = len(seen.sheets)
    bad = max(0, 900 - good - shown)
    assert text_of(seen.cells[-1]).strip() == f"{900 - shown} {words.format(bad)}"
    line = seen.cells[-1]
    ink = next(cell.ink for cell in line if cell.letter.strip())
    assert (ink == seen.red) == (bad > 0)


def test_names_beside_each_other_are_worded_alike_and_kept_apart() -> None:
    pages = [page(at, 9, [1] if at == 4 else ()) for at in range(1, 10)]
    # Names of more than one kind may stand closer together, before only their numbers are left.
    for papers, free in ((pages, 2), ([*pages, *map(sheet, (1, 2, 3))], 1)):
        for size in ROOMS:
            seen = still(found(*papers), size)
            rows = [text_of(row) for row in seen.cells if {"✓", "×"} & set(text_of(row))]
            named = [row for row in rows if "Page" in row]
            for row in named:
                assert ("of 9" in row) == ("of 9" in named[0])
            for row in rows:
                for before in row.replace("×", "✓").split("✓")[1:-1]:
                    assert len(before) - len(before.rstrip()) >= free


def test_a_page_and_a_shard_of_the_same_number_are_told_apart() -> None:
    """Ten pages and the shards in a small window. A damaged shard says so too."""

    pages = [page(at, 10) for at in range(1, 11)]
    papers = [*pages, sheet(1), sheet(1, kind="signing_sheet"), damaged()]
    for size in (SMALL_ROOM, USUAL_ROOM):
        words = still(found(*papers), size).words
        for name in ("Page 1", "Shard 1", "Key 1", "Damaged"):
            assert name in words


def test_a_key_shard_loses_its_words_one_by_one() -> None:
    """More pages never bring a longer name. It is a "Key shard" as long as that has room."""

    shards = [sheet(at, kind=kind) for kind in ("sheet", "signing_sheet") for at in (1, 2, 3)]
    names = ("Key shard 2 of 3", "Key shard 2", "Key 2")
    met = set()
    for size in ROOMS:
        cases = [
            (found(*(page(at, count) for at in range(1, count + 1)), *shards), size)
            for count in range(1, 25)
        ]
        found_names = [
            next((name for name in names if name in seen.words), "") for seen in stills(cases)
        ]
        met.update(found_names)
        order = [(*names, "").index(name) for name in found_names]
        assert order == sorted(order)
    assert met >= set(names)


def test_the_pages_keep_their_long_names_beside_a_key_shard() -> None:
    pages = [page(at, 3) for at in (1, 2, 3)]
    key = sheet(3, kind="signing_sheet")
    words = [
        seen.words for seen in stills((found(*pages, key), (width, 27)) for width in range(40, 160))
    ]
    both = [one for one in words if "Page 2 of 3" in one and "Key shard 3" in one]
    assert any("Key shard 3 of 3" in one for one in both)
    assert any("Key shard 3 of 3" not in one for one in both)


def test_a_page_grows_with_the_room() -> None:
    heights = [
        still(found(page(2, 3)), size).papers.height for size in (SMALL_ROOM, LARGE_ROOM, HUGE)
    ]
    assert heights == sorted(set(heights))
    for size, height in zip((SMALL_ROOM, LARGE_ROOM, HUGE), heights, strict=True):
        assert 0.6 * size[1] < height <= size[1]
    assert still(found(page(2, 3)), HIGH_ROOM).papers.width > 0.8 * HIGH_ROOM[0]


@pytest.mark.parametrize("size", TINY, ids=size_id)
def test_it_draws_in_the_smallest_room(size: tuple[int, int]) -> None:
    examples = dict.fromkeys(papers[0].page for papers in FOUND.values())
    states = (
        *(found(*papers) for papers in FOUND.values()),
        ScanFacts(reading=True),
        ScanFacts(over=True, problem="No codes found"),
        *(ScanFacts(example=page) for page in examples),
    )
    stills((facts, size) for facts in states)


# What moves


def test_the_light_runs_over_a_blank_paper_while_the_scan_is_read() -> None:
    example = page(1, 3).page
    assert example is not None

    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(example=example)
        assert not picture.is_moving()
        printed = _Seen.of(picture, USUAL_ROOM)
        picture.facts = ScanFacts(example=example, reading=True)
        moments = []
        for _ in range(4):
            clock.now += 0.2
            assert picture.is_moving()
            moments.append(_Seen.of(picture, USUAL_ROOM).cells)
        assert all(moment != other for moment, other in zip(moments, moments[1:], strict=False))
        # Nobody knows yet which page this is.
        assert "MAIN" in printed.words
        assert "MAIN" not in words_of(moments[0])

    with_scan(look)


@pytest.mark.parametrize("papers", FOUND.values(), ids=FOUND)
def test_the_codes_turn_one_after_the_other_and_then_nothing_moves(
    papers: tuple[ShownPaper, ...],
) -> None:
    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        clock.now += LONG
        picture.facts = found(*papers)
        start = _Seen.of(picture, USUAL_ROOM)
        assert green_and_red(start) == (0, 0)
        letters = [cell for row in start.cells for cell in row if cell.letter.strip()]
        assert all(cell.ink == cell.upper for cell in letters)
        coloured = [0]
        for _ in range(60):
            assert picture.is_moving()
            clock.now += 0.025
            coloured.append(sum(green_and_red(_Seen.of(picture, USUAL_ROOM))))
            if not picture.is_moving():
                break
        # Nothing may be left to do when the picture says that it has ended.
        end = _Seen.of(picture, USUAL_ROOM)
        assert not picture.is_moving()
        clock.now += LONG
        assert _Seen.of(picture, USUAL_ROOM) == end
        # More and more of it has its colour, not all of it at once. A cross that is drawn on a
        # code takes a little of it away again.
        cross = 16
        pairs = zip(coloured, coloured[1:], strict=False)
        assert all(later >= before - cross for before, later in pairs)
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
        ends.append(_Seen.of(picture, USUAL_ROOM))

    with_scan(look)
    assert still(found(*papers)) == ends[0]


def test_with_animations_off_the_light_stands_still() -> None:
    async def look(picture: ScanPicture, clock: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        first = _Seen.of(picture, USUAL_ROOM)
        clock.now += 0.4
        assert _Seen.of(picture, USUAL_ROOM) == first
        assert first.light in first.colours or len(first.colours) > 3
        assert not picture.is_moving()

    with_scan(look, animations=False)


def test_the_paper_of_a_test_that_was_stopped_has_no_light() -> None:
    async def look(picture: ScanPicture, _: HeldClock) -> None:
        picture.facts = ScanFacts(reading=True)
        picture.facts = ScanFacts(over=True)
        assert not picture.is_moving()
        assert len(_Seen.of(picture, USUAL_ROOM).colours) == 2

    with_scan(look)
