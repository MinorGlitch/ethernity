"""The scan that is tested, read from the cells it draws."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cached_property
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
from tests.support.samples import DESIGNS, size_id

pytestmark = pytest.mark.slow

HUGE = (245, 83)
ROOMS = [*EVERY_ROOM, HUGE]
TINY = [(1, 1), (3, 1), (12, 4)]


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
        # Middle pages share one layout. Keep the actual first and last pages,
        # including their distinct code positions and any partial final row.
        if 2 < number < total:
            middle = page_sketch(design, "A4", document, 2, total)
            return replace(middle, page_number=number)
        return page_sketch(design, "A4", document, number, total)

    printed = sketch(codes)
    here = len(printed.codes)
    read = frozenset(range(here)) - frozenset(missing)
    paper = Paper("backup", number, total, here, read, codes_in_all=codes)
    return ShownPaper(paper, printed, printed if codes is None else sketch(None))


def scan(count: int, *, design: str, last: int | None = None) -> list[ShownPaper]:
    """All pages of a backup. The last one has all codes that fit, or so many."""

    codes = None
    if last is not None:
        first, usual = (page(at, 2, design=design).paper.codes for at in (1, 2))
        codes = first + (count - 2) * usual + last
    return [page(at, count, design=design, codes=codes) for at in range(1, count + 1)]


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

    @cached_property
    def _paper_dots(self) -> list[Region]:
        return places_of(self.cells, self.paper.__eq__)

    def cross_on(self, code: Region) -> Region | None:
        """The cross that is drawn on a red code, in the colour of the paper."""

        on_code = [place for place in self._paper_dots if code.contains_region(place)]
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

    @cached_property
    def red_places(self) -> list[Region]:
        """The codes that were not read. A paper with one is red too, but far less so."""

        least = 0.7 * redness(self.red)
        return places_of(self.cells, lambda colour: redness(colour) > least)

    @cached_property
    def sheets(self) -> list[Region]:
        """Every paper, in cells across and half lines down."""
        return places_of(self.cells, self.ground.__ne__)

    @cached_property
    def _green_places(self) -> list[Region]:
        return places_of(self.cells, is_green)

    def codes_on(self, paper: Region) -> list[Region]:
        """The codes that were read, from the corner of the paper. A green band is not one."""

        green = inside(self._green_places, paper)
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

    async def run() -> list[_Seen]:
        async with on_screen(ScanPicture, animations=False) as (picture, _, _):
            seen = []
            for facts, size in cases:
                picture.facts = facts
                seen.append(_Seen.of(picture, size))
            return seen

    return asyncio.run(run())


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


@pytest.mark.parametrize(
    "size,missing",
    [(SMALL_ROOM, ()), (USUAL_ROOM, (0,)), (HIGH_ROOM, (4, 7)), (LARGE_ROOM, (0, 3, 6, 8))],
)
def test_the_status_and_coloured_codes_agree(
    size: tuple[int, int], missing: tuple[int, ...]
) -> None:
    shown = page(2, 3, missing)
    seen = still(found(shown), size)
    green, red = green_and_red(seen)
    assert green > 100
    assert len(seen.red_places) == len(missing)
    if not missing:
        assert red == 0 and "×" not in seen.words
        assert "✓ Page 2 of 3" in seen.words
        return
    assert green > red > 0
    assert text_of(seen.cells[seen.label("Page 2 of 3")]).count("×") == 1
    assert f"× Page 2 of 3, {shown.paper.codes - len(missing)} of {shown.paper.codes}" in seen.words
    for code in seen.red_places:
        _check_cross(seen, code)


def _check_cross(seen: _Seen, code: Region) -> None:
    cross = seen.cross_on(code)
    assert "×" not in letters_in(seen.cells, code)
    if code.width < 5:
        assert cross is None
        return
    assert cross and 0.4 * code.width <= cross.width == cross.height < code.width
    assert cross.x - code.x == code.right - cross.right
    assert abs((cross.y - code.y) - (code.bottom - cross.bottom)) <= 1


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


def test_all_pages_of_a_scan_are_shown_and_a_bad_one_has_its_number() -> None:
    # Full label, short label, number with a cross, then the number alone.
    cases = [
        (SMALL_ROOM, 2, "× Page 2 of 2, 11 of 12 codes"),
        (USUAL_ROOM, 5, "× Page 2 of 5"),
        (HIGH_ROOM, 12, "× Page 2"),
        (SMALL_ROOM, 12, "× 2"),
        (LARGE_ROOM, 120, "2"),
    ]
    scans = [
        (found(*(page(at, n, [1] if at == 2 else ()) for at in range(1, n + 1))), size)
        for size, n, _ in cases
    ]
    for (size, count, label), seen in zip(cases, stills(scans), strict=True):
        assert len(seen.sheets) == count and "more page" not in seen.words, size
        assert label in re.split(r"\s{2,}", seen.words), size
        green, red = green_and_red(seen)
        assert green > red > 0, size


# test_small_codes covers every cell width and every last page. Here the actual
# scanner must fit the whole batch and put the red square on the right code.
@pytest.mark.parametrize(
    "design,size,count,last",
    [
        ("sentinel", SMALL_ROOM, 12, 1),
        ("sentinel", LARGE_ROOM, 50, None),
        ("archive", SMALL_ROOM, 19, 2),
        ("archive", HIGH_ROOM, 37, None),
        ("ledger", USUAL_ROOM, 9, 1),
        ("maritime", USUAL_ROOM, 5, 2),
        ("forge", SMALL_ROOM, 3, None),
    ],
)
def test_each_scan_marks_only_the_missing_code(
    design: str, size: tuple[int, int], count: int, last: int | None
) -> None:
    papers = scan(count, design=design, last=last)
    second = papers[1]
    papers[1] = replace(second, paper=replace(second.paper, read=second.paper.read - {4}))
    seen = still(found(*papers), size)
    assert len(seen.sheets) == count
    assert seen.sheets[0].width <= 21
    for shown, paper in zip(papers, seen.sheets, strict=True):
        assert len(seen.codes_on(paper)) == len(shown.paper.read)
        assert seen.mark_on(paper) is None
    if count > 3:
        bad, good = seen.sheets[1:3]
        missing = set(seen.codes_on(good)) - set(seen.codes_on(bad))
        assert len(missing) == 1
        assert inside(seen.red_places, bad) == list(missing)
        if last:
            assert set(seen.codes_on(seen.sheets[-1])) <= set(seen.codes_on(good))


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


def test_crowding_keeps_all_papers_and_their_ticks() -> None:
    seen = still(found(*scan(120, design="sentinel")), SMALL_ROOM)
    assert len(seen.sheets) == 120 and seen.sheets[0].width < 7
    assert all(not seen.codes_on(p) and seen.mark_on(p) for p in seen.sheets)


@pytest.mark.parametrize(
    "shown",
    [page(1, 9, design="sentinel"), page(2, 9), sheet(1), sheet(1, kind="signing_sheet")],
    ids=["mixed", "full", "shard", "signing"],
)
def test_a_narrow_scan_has_centered_squares_or_one_whole_mark(shown: ShownPaper) -> None:
    widths = (4, 6, 7, 8, 11, 20, 21)
    for width, seen in zip(widths, stills((found(shown), (w, 40)) for w in widths), strict=True):
        (paper,) = seen.sheets
        assert width - 2 <= paper.width <= width
        codes = seen.codes_on(paper)
        if not codes:
            assert paper.width < 7 or shown.paper.kind != "backup"
            mark = seen.mark_on(paper)
            assert mark and mark.x == paper.width - mark.right
            continue
        assert len(codes) == shown.paper.codes
        if len(codes) == 1:
            assert shown.page
            (printed,) = shown.page.codes
            centre = (printed.x + printed.width / 2) * paper.width
            assert abs(codes[0].x + codes[0].width / 2 - centre) <= 1
        else:
            side = min(c.width for c in codes)
            usual = [c for c in codes if c.width == side]
            assert min(c.x for c in usual) == paper.width - max(c.right for c in usual)


def test_a_shard_does_not_push_the_codes_of_the_pages_out_of_the_middle() -> None:
    cases = [(SMALL_ROOM, 3), (USUAL_ROOM, 5), (HIGH_ROOM, 8)]
    scans = [(found(*scan(count, design="forge"), sheet(1)), size) for size, count in cases]
    for seen in stills(scans):
        paper = seen.sheets[0]
        codes = seen.codes_on(paper)
        assert paper.width < 22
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


def test_small_codes_grow_with_the_paper() -> None:
    shown = page(2, 9)
    widths = (7, 8, 10, 12, 14, 16, 19, 21)
    sides = []
    for seen in stills((found(shown), (width, 40)) for width in widths):
        (paper,) = seen.sheets
        codes = seen.codes_on(paper)
        assert len(codes) == shown.paper.codes
        assert len({c.size for c in codes}) == 1
        assert max(c.bottom for c in codes) >= 0.7 * paper.height
        sides.append(codes[0].width)
    assert sides == sorted(sides) and sides[-1] > sides[0]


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


@pytest.mark.parametrize(
    "size, count, code_width",
    [
        (SMALL_ROOM, 2, 6),  # Printed page.
        (HIGH_ROOM, 5, 5),  # Smallest code with a cross.
        (USUAL_ROOM, 5, 4),  # Colour alone.
        (LARGE_ROOM, 120, 1),
        (SMALL_ROOM, 37, 0),  # Whole paper marked at widths five and three.
        (SMALL_ROOM, 60, 0),
    ],
)
def test_a_bad_paper_among_others_shows_where_a_code_is_missing(
    size: tuple[int, int], count: int, code_width: int
) -> None:
    """In colour where that is all there is room for. Never with a cross that is a blot."""

    papers = [page(at, count, [4] if at == 2 else (), design="forge") for at in range(1, count + 1)]
    seen = still(found(*papers), size)
    bad, good = seen.sheets[1], [*seen.sheets[:1], *seen.sheets[2:]]
    assert all("×" not in letters_in(seen.cells, paper) for paper in good)
    codes = seen.codes_on(bad)
    if not code_width:
        assert not codes
        # The whole paper is red then, with the sign where a good one has its tick.
        marks = [seen.mark_on(paper) for paper in seen.sheets[:2]]
        assert marks[0] and marks[0].x == bad.width - marks[0].right
        assert abs(marks[0].y + marks[0].bottom - bad.height) <= 2
        assert marks[0] is not None and marks[0] == marks[1]
        assert letters_in(seen.cells, bad).strip() == "×"
        assert (
            redness(halves_in(seen.cells, bad)[0]) > 24 > redness(halves_in(seen.cells, good[0])[0])
        )
        return
    (red,) = seen.red_places
    assert bad.contains_region(red) and red.width == code_width
    _check_cross(seen, red)
    if bad.width < 22:
        assert len(codes) == 8 and red.size == codes[0].size
        # The paper is red too.
        assert redness(halves_in(seen.cells, bad)[0]) > 24


def test_a_paper_that_nobody_can_draw_has_its_mark_in_the_middle_too() -> None:
    unknown = replace(ANOTHER, paper=Paper("backup", 1, 9, 9, frozenset(range(9))))
    for shown in (ANOTHER, unknown):
        for seen in stills((found(shown), (width, 60)) for width in (4, 5, 6, 9, 21, 22, 39)):
            (paper,) = seen.sheets[:1]
            mark = seen.mark_on(paper)
            assert mark is not None and mark.x == paper.width - mark.right
            assert paper.width % 2 == 1


@pytest.mark.parametrize("design", DESIGNS)
def test_a_printed_last_page_has_its_codes_where_a_full_one_has_them(design: str) -> None:
    """The largest papers are drawn as they are printed, and with one code that could be larger."""

    usual = page(2, 3, design=design)
    first = page(1, 3, design=design).paper.codes
    # At the first printed width, in a regular window and at a large scale.
    cases = ((1, 22), (2, 32), (5, 63))
    scans = []
    for last, width in cases:
        shown = page(2, 2, design=design, codes=first + last)
        assert shown.paper.codes == last
        scans.extend((found(example), (width, 50)) for example in (shown, usual))
    pictures = iter(stills(scans))
    for last, _ in cases:
        seen, full = next(pictures), next(pictures)
        (paper,), (other,) = seen.sheets, full.sheets
        assert paper == other and paper.width > 21
        # Small green parts belong to the print.
        codes, others = (
            {code for code in one.codes_on(at) if min(code.size) > 2}
            for one, at in ((seen, paper), (full, other))
        )
        assert len(codes) == last and codes <= others


def test_with_too_many_pages_the_bad_ones_stay_and_the_rest_is_counted() -> None:
    # At 135 pages the last row still fits. One more needs a line for the count.
    cases = [
        (found(*(page(at, n, [1] if at in (3, n) else ()) for at in range(1, n + 1))), SMALL_ROOM)
        for n in (135, 136)
    ]
    full, over = stills(cases)
    assert len(full.sheets) == 135 and "more" not in full.words
    assert len(over.sheets) == 120
    assert {"3", "136"} <= {text_of(row).strip() for row in over.cells}
    assert text_of(over.cells[-1]).strip() == "16 more pages"


@pytest.mark.parametrize(
    "good, words, red",
    [
        (0, "120 more pages, not good yet", True),
        (1, "120 more pages, 119 not good yet", True),
        (120, "120 more pages", False),
    ],
)
def test_the_pages_without_room_are_told_to_be_bad_too(good: int, words: str, red: bool) -> None:
    # Half fit. Bad pages are shown first, so a good one displaces a hidden bad one.
    papers = [page(at, 240, () if at <= good else [1]) for at in range(1, 241)]
    seen = still(found(*papers), SMALL_ROOM)
    assert len(seen.sheets) == 120
    line = seen.cells[-1]
    assert text_of(line).strip() == words
    ink = next(cell.ink for cell in line if cell.letter.strip())
    assert (ink == seen.red) == red


def test_names_beside_each_other_are_worded_alike_and_kept_apart() -> None:
    pages = [page(at, 9, [1] if at == 4 else ()) for at in range(1, 10)]
    # Names of more than one kind may stand closer together, before only their numbers are left.
    for papers, free in ((pages, 2), ([*pages, *map(sheet, (1, 2, 3))], 1)):
        for seen in stills((found(*papers), size) for size in ROOMS):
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
    for size in (SMALL_ROOM, LARGE_ROOM):
        cases = [
            (found(*(page(at, count) for at in range(1, count + 1)), *shards), size)
            for count in (1, 2, 4, 8, 12, 20, 24)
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
    # At this boundary only the signing shard changes its label.
    narrow, wide = stills((found(*pages, key), (width, 27)) for width in (77, 78))
    for seen in (narrow, wide):
        assert "Page 2 of 3" in seen.words
    assert narrow.words.rstrip().endswith("✓ Key shard 3")
    assert wide.words.rstrip().endswith("✓ Key shard 3 of 3")


def test_a_page_grows_with_the_room() -> None:
    sizes = SMALL_ROOM, LARGE_ROOM, HUGE
    facts = found(page(2, 3))
    *growing, tall = stills((facts, size) for size in (*sizes, HIGH_ROOM))
    heights = [seen.papers.height for seen in growing]
    assert heights == sorted(set(heights))
    for size, height in zip(sizes, heights, strict=True):
        assert 0.6 * size[1] < height <= size[1]
    assert tall.papers.width > 0.8 * HIGH_ROOM[0]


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


async def test_the_light_runs_over_a_blank_paper_while_the_scan_is_read() -> None:
    example = page(1, 3).page
    assert example is not None

    async with on_screen(ScanPicture) as (picture, clock, _):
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


@pytest.mark.parametrize("papers", FOUND.values(), ids=FOUND)
async def test_the_codes_turn_one_after_the_other_and_then_nothing_moves(
    papers: tuple[ShownPaper, ...],
) -> None:
    async with on_screen(ScanPicture) as (picture, clock, _):
        picture.facts = ScanFacts(reading=True)
        clock.now += LONG
        picture.facts = found(*papers)
        start = _Seen.of(picture, USUAL_ROOM)
        assert green_and_red(start) == (0, 0)
        letters = [cell for row in start.cells for cell in row if cell.letter.strip()]
        assert all(cell.ink == cell.upper for cell in letters)
        coloured = [0]
        began = clock.now
        for elapsed in (0.35, 0.5, 0.6, 0.7, 0.8, 0.9, 1.05, 1.2, 1.4, 1.5):
            assert picture.is_moving()
            clock.now = began + elapsed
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
    async with on_screen(ScanPicture, animations=False) as (picture, _, _):
        picture.facts = found(*papers)
        assert _Seen.of(picture, USUAL_ROOM).words.strip()


async def test_with_animations_off_the_end_is_there_at_once() -> None:
    papers = (page(1, 2), page(2, 2, [1]))

    async with on_screen(ScanPicture) as (picture, clock, _):
        picture.facts = found(*papers)
        clock.now += LONG
        end = _Seen.of(picture, USUAL_ROOM)
    async with on_screen(ScanPicture, animations=False) as (picture, _, _):
        picture.facts = found(*papers)
        assert _Seen.of(picture, USUAL_ROOM) == end


async def test_with_animations_off_the_light_stands_still() -> None:
    async with on_screen(ScanPicture, animations=False) as (picture, clock, _):
        picture.facts = ScanFacts(reading=True)
        first = _Seen.of(picture, USUAL_ROOM)
        clock.now += 0.4
        assert _Seen.of(picture, USUAL_ROOM) == first
        assert first.light in first.colours or len(first.colours) > 3
        assert not picture.is_moving()


async def test_the_paper_of_a_test_that_was_stopped_has_no_light() -> None:
    async with on_screen(ScanPicture) as (picture, _, _):
        picture.facts = ScanFacts(reading=True)
        picture.facts = ScanFacts(over=True)
        assert not picture.is_moving()
        assert len(_Seen.of(picture, USUAL_ROOM).colours) == 2
