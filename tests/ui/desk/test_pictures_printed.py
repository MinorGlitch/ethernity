"""Pages that are drawn as their design prints them, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import chain, combinations, islice, pairwise, product
from math import ceil
from typing import TypeAlias, TypeVar, get_args

import pytest
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region

from ethernity.app.desk.pictures.fan import (
    Arrangement,
    Fan,
    PageFan,
    Paper,
    SetupPapers,
    SetupPicture,
    SheetRow,
)
from ethernity.app.desk.pictures.page import Document, PageView
from ethernity.app.desk.printing.page_sketch import (
    CodeSlot,
    Mark,
    MarkKind,
    PageSketch,
    PrintedDocument,
    page_sketch,
)
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.render.types import ShardPosition
from tests.support.cells import FEW_CODES, Drawing, draw_together, drawing, shades, stand
from tests.support.samples import DESIGNS

# From this many columns on a page is drawn as it is printed.
WIDE = 22
# A smaller paper beside a large one is, from this many columns on.
WIDE_BESIDE = 40
# Pages from the narrowest one to one that fills a large window.
WIDTHS = (WIDE, 24, 26, 31, 40, 46, 60)
EVERY_WIDTH = range(WIDE, 101)
PAPERS = ("A4", "Letter", "A5")
KINDS: tuple[DocumentKind, ...] = get_args(DocumentKind)
SHEET = ShardPosition(index=1, total=3, threshold=2)
NEW_SHEET = PrintedDocument("sheet", "replace_recovery_docs", sheet=SHEET)
# From this size on a code has loose dots.
DOTS_FROM = 9
# How much of its colour a frame has.
FRAME = 0.22
# Of 255. A mark is only drawn when it differs from the paper by the first of these, and a colour
# that differs by less than the second can hardly be seen beside it.
TOLD_APART, HARDLY_SEEN = 0.05 * 255, 10
# Two colours that no design has, to find where a paper lies.
PAINTS = ("#ff0000", "#0000ff")

Cell: TypeAlias = tuple[int, int]
# What tells one of several pages from the others.
Case = TypeVar("Case", bound=Hashable)
# Where a list starts, in half cells: on one, and on several parts of one.
STARTS = (12.0, 12.3, 12.45, 12.8)
# A mark that is too small to be seen. With it a page has marks, but nothing of them is drawn.
UNSEEN = Mark(kind="fill", x=0, y=0, width=0, height=0, colour="#000000")


def _printed(kind: DocumentKind) -> PrintedDocument:
    is_sheet = kind in ("sheet", "signing_sheet")
    return PrintedDocument(
        kind, "kit" if kind == "kit" else "backup", sheet=SHEET if is_sheet else None
    )


def _sketch(
    design: str, kind: DocumentKind = "backup", number: int = 1, paper: str = "A4"
) -> PageSketch:
    """One of the three pages of a document."""
    return page_sketch(design, paper, _printed(kind), number, 3)


@dataclass(frozen=True)
class Asked:
    """A page to draw. It is ``width`` columns wide, and says its number only when ``numbered``."""

    page: PageSketch
    width: int
    kind: DocumentKind = "backup"
    numbered: bool = False
    holds_passphrase: bool = False


def _draw(pages: Iterable[Asked]) -> list[Drawing]:
    """Draw pages in one app, each in a place that is just wide enough. Only the page is left."""
    asked = list(pages)

    async def run() -> list[Drawing]:
        views = {(each.width, each.numbered): PageView() for each in asked}
        for (width, numbered), view in views.items():
            # Behind a page without a number there are two more, each a column further.
            view.styles.width = width if numbered else width + 2
            # As many lines as the longest paper needs, and those of the pages behind.
            view.styles.height = round(width * 0.75) + 2
            view.styles.position = "absolute"
        async with stand(Container(*views.values()), size=(120, 60)):
            return [_draw_into(views[each.width, each.numbered], each) for each in asked]

    return asyncio.run(run())


def _draw_apart(*lists: Iterable[Asked]) -> list[list[Drawing]]:
    """Draw several lists of pages in one app, and keep them apart."""
    asked = [list(pages) for pages in lists]
    pictures = iter(_draw(chain.from_iterable(asked)))
    return [list(islice(pictures, len(pages))) for pages in asked]


def _draw_into(view: PageView, asked: Asked) -> Drawing:
    view.document = Document(
        kind=asked.kind,
        page=asked.page,
        name="NAME",
        pages=1 if asked.numbered else None,
        holds_passphrase=asked.holds_passphrase,
    )
    picture = drawing(view)
    # The first column has nothing but the page. The desk is below it.
    desk = picture.halves[-1][0]
    rows = [y for y, row in enumerate(picture.halves) if row[0] != desk]
    top, end = rows[0], rows[-1] + 1
    return Drawing(
        [row[: asked.width] for row in picture.halves[top:end]],
        [line[: asked.width] for line in picture.letters[top // 2 : end // 2]],
    )


def _codes(picture: Drawing, page: PageSketch) -> list[Region]:
    """Find the codes: the fields with the colours of codes, from the top and from the left."""
    of_codes = shades(page)
    cells = {place: colour for place, colour in _cells(picture).items() if colour in of_codes}
    fields = _fields(dict.fromkeys(cells, "code"))
    # Text can have the colour of a corner, but it has no tile.
    return [_block(field) for field in fields if any(cells[cell] == of_codes[0] for cell in field)]


def _cells(picture: Drawing) -> dict[Cell, str]:
    return {(x, y): colour for y, row in enumerate(picture.halves) for x, colour in enumerate(row)}


def _fields(cells: Mapping[Cell, str]) -> list[list[Cell]]:
    """The cells that are next to each other and have one colour, from the top and from the left."""
    left, fields = dict(cells), []
    for start in sorted(cells, key=lambda cell: (cell[1], cell[0])):
        if start not in left:
            continue
        colour, field = left.pop(start), [start]
        for x, y in field:
            for beside in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if left.get(beside) == colour:
                    del left[beside]
                    field.append(beside)
        fields.append(field)
    return fields


def _block(field: Sequence[Cell]) -> Region:
    """The rows and columns that a field fills. A mark or a word at its edge is no part of it."""
    spans = []
    for axis in (0, 1):
        counts = Counter(cell[axis] for cell in field)
        full = [place for place, count in counts.items() if 3 * count > 2 * max(counts.values())]
        spans.append((min(full), max(full) + 1))
    (left, right), (top, bottom) = spans
    return Region(left, top, right - left, bottom - top)


def _titles(picture: Drawing, page: PageSketch) -> list[Region]:
    """Where the title of the page stands, in half cells. Papers beside each other have several."""
    return [
        Region(words.start(), 2 * line, len(words[0]), 2)
        for line, letters in enumerate(picture.letters)
        for words in re.finditer(r"\S+(?: \S+)*", letters)
        if page.title.startswith(words[0])
    ]


def _colours_in(picture: Drawing, region: Region) -> list[list[str]]:
    x, y, width, height = region.intersection(
        Region(0, 0, len(picture.halves[0]), len(picture.halves))
    )
    return [row[x : x + width] for row in picture.halves[y : y + height]]


def _rows_of(page: PageSketch, width: int) -> int:
    """How many half cells a page is high. It ends with a whole line."""
    return 2 * round(width * page.height_mm / page.width_mm / 2)


def _with_only_cards(page: PageSketch, width: int) -> PageSketch:
    """The page without its texts, its frames and its lines, which are half a cell high."""
    rows = _rows_of(page, width)
    cards = [mark for mark in page.marks if mark.kind == "fill" and round(mark.height * rows) > 1]
    return replace(page, marks=(*cards, UNSEEN))


def _only_cards_of(asked: Asked) -> Asked:
    return replace(asked, page=_with_only_cards(asked.page, asked.width))


# The codes


@pytest.mark.parametrize("numbered", [False, True])
@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", ["archive", "ledger", "maritime"])
def test_twelve_codes_have_one_size_and_the_same_gaps_everywhere(
    design: str, paper: str, numbered: bool
) -> None:
    page = _sketch(design, paper=paper)
    assert len(page.codes) == 12
    pictures = _draw(Asked(page, width, numbered=numbered) for width in WIDTHS)
    uneven: dict[int, object] = {}
    for width, picture in zip(WIDTHS, pictures, strict=True):
        codes = _codes(picture, page)
        columns, rows = (sorted({place[axis] for place in codes}) for axis in (0, 1))
        sizes = {code.size for code in codes}
        gaps = [{b - a for a, b in pairwise(line)} for line in (columns, rows)]
        whole = len(codes) == len(columns) * len(rows) == 12
        square = all(across == down for across, down in sizes)
        if not (whole and square and len(sizes) == 1 and [len(each) for each in gaps] == [1, 1]):
            uneven[width] = (len(codes), sizes, gaps)
    assert not uneven


def _have_rows_and_columns(page: PageSketch) -> bool:
    columns, rows, sizes = (
        {round(getattr(code, name), 3) for code in page.codes} for name in ("x", "y", "width")
    )
    return len(columns) > 1 and len(rows) > 1 and len(sizes) == 1


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", DESIGNS)
def test_no_text_touches_the_codes_that_stand_in_rows_and_columns(design: str, paper: str) -> None:
    sketches = [_sketch(design, kind, n, paper) for kind in ("backup", "kit") for n in (1, 2)]
    pages = [page for page in sketches if page.codes and _have_rows_and_columns(page)]
    assert pages
    asked = [Asked(page, width) for page in pages for width in WIDTHS]
    pictures, bare = _draw_apart(asked, map(_only_cards_of, asked))
    touched = set()
    for each, picture, cards in zip(asked, pictures, bare, strict=True):
        of_codes = set(shades(each.page))
        for code in _codes(picture, each.page):
            for edge in _edges_around(code):
                beside = _colours_in(picture, edge)
                is_free = not {colour for row in beside for colour in row} & of_codes
                if not is_free or beside != _colours_in(cards, edge):
                    touched.add((each.page.title, each.page.page_number, each.width, edge))
    assert not touched


def _edges_around(code: Region) -> list[Region]:
    """The half cells right above, below and on both sides of a code."""
    x, y, width, height = code
    return [
        Region(x, y - 1, width, 1),
        Region(x, code.bottom, width, 1),
        Region(x - 1, y, 1, height),
        Region(code.right, y, 1, height),
    ]


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_codes_that_are_printed_in_one_size_have_one_size_and_one_step(
    design: str, paper: str
) -> None:
    sketches = [_sketch(design, kind, n, paper) for kind in ("backup", "kit") for n in (1, 2)]
    asked = [Asked(page, width) for page in sketches if page.codes for width in (*WIDTHS, 80, 100)]
    uneven = set()
    for each, picture in zip(asked, _draw(asked), strict=True):
        codes = _codes(picture, each.page)
        assert len(codes) == len(each.page.codes)
        for group in _by_printed_size(each.page, codes):
            columns, rows = (sorted({code[axis] for code in group}) for axis in (0, 1))
            steps = [{b - a for a, b in pairwise(places)} for places in (columns, rows)]
            sides = {side for code in group for side in code.size}
            if len(sides) > 1 or max(map(len, steps)) > 1:
                uneven.add((each.page.page_number, each.width))
    assert not uneven


def _by_printed_size(page: PageSketch, codes: Sequence[Region]) -> list[list[Region]]:
    """The codes that were found, those that are printed in one size together."""
    # They are found from the top to the bottom, and from left to right.
    printed = sorted(page.codes, key=lambda code: (round(code.y, 3), code.x))
    sizes = [round(code.width, 2) for code in printed]
    pairs = list(zip(sizes, codes, strict=True))
    return [[code for size, code in pairs if size == one] for one in sorted(set(sizes))]


def test_the_corners_and_dots_of_a_code_follow_its_size() -> None:
    width, sides = 60, range(3, 31)
    sheet = replace(_sketch("archive", "sheet"), marks=(UNSEEN,))
    slots = [replace(sheet.codes[0], x=0.2, y=0.3, width=side / width) for side in sides]
    pages = [replace(sheet, codes=(slot,)) for slot in slots]
    pictures = _draw(Asked(page, width) for page in pages)
    for side, page, picture in zip(sides, pages, pictures, strict=True):
        ((x, y, *size),) = _codes(picture, page)
        assert size == [side, side]
        _, dot, corner = shades(page)
        sign = [row[x : x + side] for row in picture.halves[y : y + side]]
        wide = next((i for i, colour in enumerate(sign[0]) if colour != corner), side)
        assert wide == (1 if side < 5 else 2 if side < 7 else 3 if side < 14 else 5), side
        if wide >= 3:
            # It is a ring.
            assert sign[1][:wide] == [corner, *sign[1][1 : wide - 1], corner], side
            assert corner not in sign[1][1 : wide - 1], side
        assert any(dot in row for row in sign) == (side >= DOTS_FROM), side


def test_only_large_codes_have_loose_dots() -> None:
    page = _sketch("archive")
    asked = [
        Asked(replace(page, codes=page.codes[:count]), width)
        for count in (4, 12)
        for width in (30, 40, 60)
    ]
    for each, picture in zip(asked, _draw(asked), strict=True):
        count, width = len(each.page.codes), each.width
        codes = _codes(picture, each.page)
        assert len(codes) == count, width
        assert all((code.width >= DOTS_FROM) == (width >= 40) for code in codes), (count, width)
        dot = shades(each.page)[1]
        has_dots = [any(dot in row for row in _colours_in(picture, code)) for code in codes]
        assert has_dots == [width >= 40] * count, width


@pytest.mark.parametrize("design", ["archive", "ledger", "maritime"])
def test_the_dots_of_a_page_full_of_codes_are_fewer_and_fainter(design: str) -> None:
    """It would be a wall of dots."""
    widths = (40, 60, 100)
    many = _sketch(design)
    few = replace(many, codes=many.codes[:FEW_CODES])
    assert many.paper is not None
    pictures = _draw_apart(*([Asked(page, width) for width in widths] for page in (few, many)))
    for width, *both in zip(widths, *pictures, strict=True):
        contrasts, shares = [], []
        for page, other, picture in zip((few, many), (many, few), both, strict=True):
            tile, dot, _ = shades(page)
            assert shades(other)[1] not in picture.colours(), width
            cells = Counter(
                colour
                for code in _codes(picture, page)
                for row in _colours_in(picture, code)
                for colour in row
            )
            contrasts.append(Color.parse(many.paper).brightness - Color.parse(dot).brightness)
            shares.append(cells[dot] / (cells[dot] + cells[tile]))
        assert contrasts[0] > contrasts[1], width
        assert shares[0] > shares[1] > 0, width


# What is printed around one code


@dataclass(frozen=True)
class Found:
    """The codes on a page, and the half cells that some marks take there."""

    codes: list[Region]
    cells: list[Cell]


def _distances(outer: Region, inner: Region) -> tuple[int, int, int, int]:
    """How far the inner one is from the edges of the other: left, right, top and bottom."""
    return (
        inner.x - outer.x,
        outer.right - inner.right,
        inner.y - outer.y,
        outer.bottom - inner.bottom,
    )


def _printed_distances(code: CodeSlot, frame: Mark, width: int, rows: int) -> list[float]:
    """How far a frame is printed from each side of a code, in half cells."""
    return [
        (code.x - frame.x) * width,
        (frame.x + frame.width - code.x - code.width) * width,
        (code.y - frame.y) * rows,
        (frame.y + frame.height - code.y - code.height) * rows,
    ]


def _frames_around(page: PageSketch, code: CodeSlot) -> list[Mark]:
    """The frames around this code alone, the largest first."""
    return [
        mark
        for mark in page.marks
        if mark.kind == "frame" and [each for each in page.codes if _holds(mark, each)] == [code]
    ]


def _holds(mark: Mark, code: CodeSlot) -> bool:
    return min(_printed_distances(code, mark, 1, 1)) > 0


def _without(page: PageSketch, marks: Collection[Mark]) -> PageSketch:
    """The page with these marks in the colour of the paper, so that nothing of them is seen."""
    assert page.paper is not None
    blank = page.paper
    return replace(
        page,
        marks=tuple(replace(each, colour=blank) if each in marks else each for each in page.marks),
    )


def _find(page: PageSketch, wanted: Collection[Mark], widths: Sequence[int]) -> list[Found]:
    """What is drawn of these marks at each width. All other frames are left out for it."""
    frames = [mark for mark in page.marks if mark.kind == "frame"]
    with_them = _without(page, [mark for mark in frames if mark not in wanted])
    without = _without(page, [*frames, *wanted])
    shown, bare = _draw_apart(*([Asked(each, w) for w in widths] for each in (with_them, without)))
    found = []
    for picture, other in zip(shown, bare, strict=True):
        before = _cells(other)
        changed = [cell for cell, colour in _cells(picture).items() if colour != before[cell]]
        found.append(Found(_codes(other, page), changed))
    return found


def _around(field: Collection[Cell]) -> Region:
    columns, rows = zip(*field, strict=True)
    left, top = min(columns), min(rows)
    return Region(left, top, max(columns) - left + 1, max(rows) - top + 1)


def _is_pale(page: PageSketch, frame: Mark) -> bool:
    assert page.paper is not None
    return FRAME * _apart(frame.colour, page.paper) < TOLD_APART


def _loose_at(page: PageSketch, frame: Mark, widths: Sequence[int]) -> dict[int, object]:
    """The widths at which a frame stands loose around the first code, or is not there."""
    (code, *_), loose = page.codes, {}
    for width, found in zip(widths, _find(page, [frame], widths), strict=True):
        tile, rows = max(found.codes, key=lambda tile: tile.width), _rows_of(page, width)
        assert tile.size == (round(code.width * width),) * 2
        printed = _printed_distances(code, frame, width, rows)
        on_two_sides = sorted(int(side + 0.5) for side in printed) == [0, 0, 1, 1]
        if not found.cells and (
            tile.width + 2 * min(printed) < 11 or max(printed) <= 0.5 or on_two_sides
        ):
            # It is as small as a blot, or under the edge of the code. Or it would be seen on two
            # opposite sides only: a frame has four sides or none.
            continue
        # A side that is under the edge of the code can't be seen.
        distances = _distances(_around([*found.cells, *_corners_of(tile)]), tile)
        # On two sides it is as far from the code when it is so in print.
        is_even = all(
            distances[one] == distances[other]
            for one, other in combinations(range(4), 2)
            if abs(printed[one] - printed[other]) < 0.1
        )
        is_near = all(abs(is_at - at) <= 0.6 for is_at, at in zip(distances, printed, strict=True))
        if not (is_even and is_near):
            loose[width] = distances
    return loose


def _corners_of(region: Region) -> list[Cell]:
    return [(region.x, region.y), (region.right - 1, region.bottom - 1)]


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_the_frame_of_the_large_code_is_as_far_from_it_on_all_sides(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    (frame,) = _frames_around(page, page.codes[0])
    assert not _is_pale(page, frame)
    assert not _loose_at(page, frame, EVERY_WIDTH)


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_the_corners_of_the_frame_of_the_large_code_lie_on_the_frame(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    (frame,) = _frames_around(page, page.codes[0])
    corners = [
        mark
        for mark in page.marks
        if mark.kind == "fill" and mark.colour == "#f2a20d" and mark.width < 0.1
    ]
    # Two strokes at each.
    assert len(corners) == 8
    apart, widths = {}, EVERY_WIDTH[::3]
    frames, strokes = (_find(page, marks, widths) for marks in ([frame], corners))
    for width, one, other in zip(widths, frames, strokes, strict=True):
        if not (one.cells and other.cells):
            continue
        around, drawn = _around(one.cells), set(other.cells)
        inside = {(x, y) for x, y in drawn if around.shrink((1, 1, 1, 1)).contains(x, y)}
        tips = {(x, y) for x in (around.x, around.right - 1) for y in (around.y, around.bottom - 1)}
        if _around(drawn) != around or inside or not tips <= drawn:
            apart[width] = (around, inside, tips - drawn)
    assert not apart
    assert sum(bool(found.cells) for found in strokes) > 15


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("document", [_printed("sheet"), NEW_SHEET], ids=["sheet", "new-sheet"])
def test_the_four_ticks_around_the_code_of_a_sheet_are_alike(
    document: PrintedDocument, paper: str
) -> None:
    """They are printed a little outside the card of the code."""
    page = page_sketch("sentinel", paper, document, 1, 1)
    strokes = [
        mark
        for mark in page.marks
        if mark.kind == "fill" and mark.colour == "#f2a20d" and mark.width < 0.05 and mark.y > 0.2
    ]
    # Two at each corner.
    assert len(strokes) == 8
    unlike, seen, widths = {}, 0, EVERY_WIDTH
    for width, found in zip(widths, _find(page, strokes, widths), strict=True):
        ((x, y, side, _),) = found.codes
        drawn = set(found.cells)
        seen += bool(drawn)
        # As in a mirror, from left to right and from top to bottom.
        across = {(2 * x + side - 1 - column, row) for column, row in drawn}
        down = {(column, 2 * y + side - 1 - row) for column, row in drawn}
        if not drawn == across == down:
            unlike[width] = sorted(drawn ^ across | drawn ^ down)
    assert not unlike
    assert seen > 20


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_the_caption_below_the_large_code_does_not_touch_its_frame(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    code = page.codes[0]
    (frame,) = _frames_around(page, code)
    below = [mark for mark in _texts(page) if mark.y > frame.y + frame.height and mark.x > code.x]
    caption = min(below, key=lambda mark: mark.y)
    free = caption.y - frame.y - frame.height
    # Not checked where less than half of a half cell is free in print: there they touch.
    widths = [width for width in EVERY_WIDTH[:25] if free * _rows_of(page, width) >= 0.5]
    frames, captions = (_find(page, [mark], widths) for mark in (frame, caption))
    touched, seen = {}, 0
    for width, one, other in zip(widths, frames, captions, strict=True):
        if one.cells and other.cells:
            seen += 1
            end, top = _around(one.cells).bottom, _around(other.cells).y
            if top <= end:
                touched[width] = (end, top)
    assert not touched
    assert seen > 15


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", ["archive", "ledger", "maritime"])
def test_a_page_with_one_row_of_codes_keeps_the_line_above_them(design: str, paper: str) -> None:
    page = page_sketch(design, paper, PrintedDocument("backup", codes=2), 1, 1)
    assert len(page.codes) == 2
    assert page.codes[0].y == page.codes[1].y
    lines = [
        mark
        for mark in page.marks
        if mark.kind == "fill"
        and mark.width > 0.8
        and mark.height < 0.01
        and mark.y < page.codes[0].y
    ]
    line, widths = max(lines, key=lambda mark: mark.y), (31, 40, 60)
    for width, found in zip(widths, _find(page, [line], widths), strict=True):
        assert found.cells
        # The card of a code can lie on its left part.
        drawn = _around(found.cells)
        assert drawn.height == 1
        assert abs(drawn.right - (line.x + line.width) * width) <= 1


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", ["ledger", "maritime"])
def test_the_codes_in_one_column_keep_their_cards(design: str, paper: str) -> None:
    page = _sketch(design, paper=paper)
    left = min(code.x for code in page.codes)
    page = replace(page, codes=tuple(code for code in page.codes if code.x - left < 0.01))
    assert len(page.codes) == 4
    cards = [
        mark
        for mark in page.marks
        if mark.kind == "fill" and mark.width < 0.5 and any(_holds(mark, c) for c in page.codes)
    ]
    assert len(cards) == 4
    for found in _find(page, cards, (40, 60)):
        drawn = set(found.cells)
        assert len(found.codes) == 4
        assert all((code.right, code.y) in drawn for code in found.codes)


# On A5 the designs print no frame around the code of a sheet.
@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("kind", ["sheet", "signing_sheet"])
@pytest.mark.parametrize("design", DESIGNS)
def test_the_frame_of_the_code_of_a_sheet_is_as_far_from_it_on_all_sides(
    design: str, kind: DocumentKind, paper: str
) -> None:
    page = _sketch(design, kind, paper=paper)
    frames = _frames_around(page, page.codes[0])
    assert frames
    for frame in frames:
        if _is_pale(page, frame):
            assert not any(found.cells for found in _find(page, [frame], WIDTHS))
        else:
            assert not _loose_at(page, frame, EVERY_WIDTH[::5])


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", DESIGNS)
def test_the_frames_of_the_code_of_a_sheet_have_four_sides_or_none(design: str, paper: str) -> None:
    """Together: a design can print two, and the box of the second can cover the first."""
    page = _sketch(design, "sheet", paper=paper)
    code = page.codes[0]
    frames = [frame for frame in _frames_around(page, code) if not _is_pale(page, frame)]
    halved, seen = {}, 0
    for width, found in zip(EVERY_WIDTH, _find(page, frames, EVERY_WIDTH), strict=True):
        tile, rows = max(found.codes, key=lambda tile: tile.width), _rows_of(page, width)
        # Printed a whole half cell from the code on every side, a frame is seen.
        clear = any(min(_printed_distances(code, frame, width, rows)) >= 1 for frame in frames)
        sides = _distances(_around([*found.cells, *_corners_of(tile)]), tile)
        seen += bool(found.cells)
        if 0 < sum(map(bool, sides)) < 4 or (clear and not found.cells):
            halved[width] = sides
    assert not halved
    assert seen > 20 or not frames


@pytest.mark.parametrize("paper", PAPERS)
def test_the_small_codes_and_their_cards_have_one_size_and_do_not_touch(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    # Another frame can be inside of the card.
    cards = [_frames_around(page, code)[0] for code in page.codes[1:]]
    assert len(cards) >= 2
    uneven, seen = {}, 0
    for width, found in zip(EVERY_WIDTH, _find(page, cards, EVERY_WIDTH), strict=True):
        _, *small = found.codes
        drawn = [_around(field) for field in _fields(dict.fromkeys(found.cells, "card"))]
        steps = {after.x - before.x for before, after in pairwise(small)}
        is_even = len({(code.y, *code.size) for code in small}) == len(steps) == 1
        if drawn:
            seen += 1
            # Cards that touch would be found as one.
            is_even = is_even and len(drawn) == len(small)
            is_even = is_even and len(set(map(_distances, drawn, small))) == 1
        if not is_even or len(small) != len(cards):
            uneven[width] = (small, drawn)
    assert not uneven
    # On a narrow page the cards are too small to be drawn. On A5 their frames are pale.
    assert seen > 50 or _is_pale(page, cards[0])


@pytest.mark.parametrize("paper", PAPERS)
def test_the_heading_of_a_card_does_not_touch_its_code(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    words = [mark for mark in page.marks if mark.kind == "words"]
    # On a wider page the gap is larger.
    touched, widths = set(), EVERY_WIDTH[:30]
    for width, found in zip(widths, _find(page, words, widths), strict=True):
        above = {(x, code.y - 1) for code in found.codes[1:] for x in range(code.x, code.right)}
        if above & set(found.cells) and _gap_above(page, page.codes[1], width) >= 0.5:
            touched.add(width)
    assert not touched


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_the_text_above_the_code_of_a_sheet_does_not_touch_it(design: str, paper: str) -> None:
    touched, widths = set(), EVERY_WIDTH[:10]
    for kind in ("sheet", "signing_sheet"):
        page = _sketch(design, kind, paper=paper)
        words = [mark for mark in page.marks if mark.kind == "words"]
        for width, found in zip(widths, _find(page, words, widths), strict=True):
            (code,) = found.codes
            above = {(x, code.y - 1) for x in range(code.x, code.right)}
            if above & set(found.cells) and _gap_above(page, page.codes[0], width) >= 0.5:
                touched.add((kind, width))
    assert not touched


def _gap_above(page: PageSketch, code: CodeSlot, width: int) -> float:
    """How much is free in print between a code and the text above it, in half cells."""
    ends = [
        mark.y + mark.height
        for mark in page.marks
        if mark.kind == "words"
        and mark.y + mark.height <= code.y
        and mark.x < code.x + code.width
        and code.x < mark.x + mark.width
    ]
    return (code.y - max(ends)) * _rows_of(page, width)


# Boxes, lines and text


def _half_cells(
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    kind: MarkKind = "fill",
    colour: str = "#000000",
    line: float = 0,
) -> Mark:
    """A mark that is this many half cells large on a page of 50 columns."""
    across, down = 50, _rows_of(_sketch("archive"), 50)
    return Mark(
        kind=kind,
        x=x / across,
        y=y / down,
        width=width / across,
        height=height / down,
        colour=colour,
        line=line / down,
    )


def _blocks(*marks: Mark) -> list[Region]:
    """Draw a page with these marks only, and find what is on it, from the top and from the left."""
    return _blocks_of_each({"the page": marks})["the page"]


def _blocks_of_each(pages: Mapping[Case, Sequence[Mark]]) -> dict[Case, list[Region]]:
    """Draw pages in one app, each with only its own marks, and find what is on each of them."""
    empty = replace(_sketch("archive"), codes=())
    asked = [Asked(replace(empty, marks=tuple(marks)), 50) for marks in pages.values()]
    pictures = zip(asked, _draw(asked), strict=True)
    blocks = [_blocks_of(picture, each.page) for each, picture in pictures]
    return dict(zip(pages, blocks, strict=True))


def _blocks_of(picture: Drawing, page: PageSketch) -> list[Region]:
    """What is on a page, each field of one colour by itself."""
    cells = {place: colour for place, colour in _cells(picture).items() if colour != page.paper}
    return [_block(field) for field in _fields(cells)]


def test_the_same_small_squares_are_the_same_squares_everywhere() -> None:
    starts = [5 + 7.3 * place for place in range(6)]
    pages = {
        side: [_half_cells(at, at + 5, side, side) for at in starts]
        for side in (0.9, 1.4, 1.5, 1.6, 2.2, 2.5, 2.9)
    }
    for side, blocks in _blocks_of_each(pages).items():
        assert len(blocks) == len(starts), side
        assert {size for block in blocks for size in block.size} == {round(side)}


def test_the_rows_of_a_short_list_have_one_step() -> None:
    """Whatever the step is. In a longer list a row could be too far from where it is printed."""
    steps = (3.3, 3.56, 4.53, 4.7, 5.0, 6.2, 9.54)
    pages = {
        (count, step, start): [
            _half_cells(6, start + place * step, 30, 1, kind="words", line=1)
            for place in range(count)
        ]
        for count, step, start in product((3, 4), steps, STARTS)
    }
    for (count, step, start), blocks in _blocks_of_each(pages).items():
        tops = [block.y for block in blocks]
        assert len(tops) == count, (step, start)
        steps_drawn = {below - above for above, below in pairwise(tops)}
        assert steps_drawn == {round(step)}, (count, step, start)


def test_the_rows_of_a_long_list_stay_where_they_are_printed() -> None:
    printed = [12 + 3.4 * place for place in range(12)]
    rows = [_half_cells(6, y, 30, 1, kind="words", line=1) for y in printed]
    tops = [block.y for block in _blocks(*rows)]
    assert all(abs(top - y) <= 0.5 for top, y in zip(tops, printed, strict=True))


def test_the_text_of_every_row_of_a_list_is_as_far_below_the_box_of_its_row() -> None:
    """The text of a row can have more lines than that of the others."""
    pages = {}
    for step, below, start in product((5.3, 5.7, 6.4), (0, 0.4, 0.8, 1.3), STARTS):
        tops = [start + place * step for place in range(3)]
        boxes = [_half_cells(6, top, 2, 2) for top in tops]
        text = [
            _half_cells(12, top + below, 20, 2 * lines, kind="words", line=2)
            for top, lines in zip(tops, (1, 2, 1), strict=True)
        ]
        pages[step, below, start] = [*boxes, *text]
    for case, blocks in _blocks_of_each(pages).items():
        drawn = [block.y for block in blocks if block.width == 2]
        lines = [block.y for block in blocks if block.width > 2]
        assert (len(drawn), len(lines)) == (3, 4), case
        # The third line is the second one of its row.
        firsts = [lines[0], lines[1], lines[3]]
        assert len({line - box for line, box in zip(firsts, drawn, strict=True)}) == 1, case


@pytest.mark.parametrize(
    "start,drawn",
    [
        # In step a half cell below the nearest place.
        (12.73, [13, 18, 23, 28]),
        (12.9, [13, 18, 23, 28]),
        # The other place in step is above the nearest one, so each row is where it is printed.
        (12.6, [13, 17, 22, 26]),
    ],
)
def test_a_box_of_a_list_is_never_drawn_without_the_text_of_its_row(
    start: float, drawn: Sequence[int]
) -> None:
    """Nearest to where it is printed, the first text would touch the heading above the list."""
    tops = [start + place * 4.53 for place in range(4)]
    boxes = [_half_cells(6, top, 1.2, 1.2) for top in tops]
    texts = [_half_cells(10, top, 20, 1, kind="words", line=1) for top in tops]
    pages = {
        heading: [_half_cells(6, heading, 14, 1, kind="words", line=1), *boxes, *texts]
        for heading in (10.9, 11.16, 11.4)
    }
    alone, *others = _blocks_of_each({None: [*boxes, *texts], **pages}).items()

    assert [block.y for block in alone[1]] == [top for top in (12, 17, 22, 27) for _ in range(2)]
    assert len(others) == 3
    for heading, blocks in others:
        assert [(block.y, block.width) for block in blocks] == [
            (11, 14),
            *((top, wide) for top in drawn for wide in (1, 20)),
        ], heading


def test_all_the_text_of_a_row_goes_with_its_row() -> None:
    """Two of the rows have a second text, which is too few for a list of its own."""
    pages = {}
    for step, start in product((5.3, 5.7, 6.4), STARTS):
        tops = [start + place * step for place in range(3)]
        pages[step, start] = [
            *(_half_cells(6, top, 2, 2) for top in tops),
            *(_half_cells(12, top, 10, 1, kind="words", line=1) for top in tops),
            *(_half_cells(28, top + 2.4, 6, 1, kind="words", line=1) for top in tops[:2]),
        ]
    for case, blocks in _blocks_of_each(pages).items():
        boxes, seconds = ([block.y for block in blocks if block.width == wide] for wide in (2, 6))
        assert (len(boxes), len(seconds)) == (3, 2), case
        assert seconds[0] - boxes[0] == seconds[1] - boxes[1], case


@pytest.mark.parametrize("design", ["sentinel", "forge"])
@pytest.mark.parametrize("width", [60, 90])
def test_the_lines_of_an_inventory_have_one_step(design: str, width: int) -> None:
    """Each row has a name and below it a longer line. Both are in a box that is too pale to see."""
    page = _sketch(design, "inventory", paper="A5")
    boxes = [mark for mark in page.marks if mark.kind == "fill" and mark.height > 0.05]
    assert len(boxes) == 6
    text = [
        mark
        for mark in page.marks
        if mark.kind == "words"
        and mark.x < 0.5
        and any(box.y < mark.y < box.y + box.height for box in boxes)
    ]
    (lines,) = _text_lines(page, text, [width])
    assert len(lines) == len(text) == 12
    for same in (lines[::2], lines[1::2]):
        assert len({below.y - above.y for above, below in pairwise(same)}) == 1


def _text_lines(
    page: PageSketch, words: Collection[Mark], widths: Sequence[int]
) -> list[list[Region]]:
    """The lines that are drawn of some texts at each width, from the top and from the left."""
    return [
        [_around(field) for field in _fields(dict.fromkeys(found.cells, "text"))]
        for found in _find(page, words, widths)
    ]


def test_a_list_stays_where_it_is_printed_when_one_step_would_hide_a_line_beside_it() -> None:
    rows = [_half_cells(6, y, 30, 1, kind="words", line=1) for y in (12, 15.4, 18.8)]
    # A half cell is free between this one and where the rows above and below it are printed.
    beside = _half_cells(8, 17, 20, 1, kind="words", line=1)
    drawn = _blocks_of_each({"alone": rows, "beside": [*rows, beside]})
    assert [block.y for block in drawn["alone"]] == [12, 15, 18]
    assert [block.y for block in drawn["beside"]] == [12, 15, 17, 19]


UPDATE = PrintedDocument("backup", "add_files")


def _without_lists(page: PageSketch) -> PageSketch:
    """The page with every mark in a colour that is hardly another one, but its own.

    Marks of several colours are no list, so each one is drawn where it is printed.
    """
    seen: Counter[str] = Counter()
    marks = []
    for mark in page.marks:
        red, green, blue = Color.parse(mark.colour).rgb
        shift = seen[mark.colour] if blue < 128 else -seen[mark.colour]
        seen[mark.colour] += 1
        marks.append(replace(mark, colour=Color(red, green, blue + shift).hex.lower()))
    return replace(page, marks=tuple(marks))


@pytest.mark.parametrize(
    ("page", "widths"),
    [
        # One step would lay a line of the instructions against another one.
        (_sketch("archive", "kit", 3, "Letter"), (38, 82, 94)),
        (_sketch("archive", "kit", 3, "A4"), (35, 75, 86)),
        # One step would lay a line against another one, or the second line among the codes.
        (page_sketch("archive", "Letter", UPDATE, 1, 2), (77, 85, 92)),
        (page_sketch("archive", "A4", UPDATE, 1, 2), (70, 78, 85)),
    ],
    ids=["instructions-Letter", "instructions-A4", "codes-Letter", "codes-A4"],
)
def test_a_list_in_one_step_hides_no_line_that_is_seen_where_it_is_printed(
    page: PageSketch, widths: Sequence[int]
) -> None:
    as_printed = _without_lists(page)
    drawn, printed = (
        [len(lines) for lines in _text_lines(each, _texts(each), widths)]
        for each in (page, as_printed)
    )
    fewer = {
        width: (now, before)
        for width, now, before in zip(widths, drawn, printed, strict=True)
        if now < before
    }
    assert not fewer


def _texts(page: PageSketch) -> list[Mark]:
    return [mark for mark in page.marks if mark.kind == "words"]


def test_rows_at_uneven_distances_stay_where_they_are_printed() -> None:
    pages = {
        printed: [_half_cells(6, y, 30, 1, kind="words", line=1) for y in printed]
        for printed in ((12, 16.4, 22), (12.4, 18, 22.4), (12, 15, 18.6, 22))
    }
    for printed, blocks in _blocks_of_each(pages).items():
        assert [block.y for block in blocks] == [round(y) for y in printed]


def test_rows_that_touch_in_print_touch_here_and_do_not_overlap() -> None:
    pages = {
        (high, start): [_half_cells(6, start + place * high, 30, high) for place in range(3)]
        for high, start in product((4.4, 4.6, 5.4, 5.6), STARTS)
    }
    for (high, start), blocks in _blocks_of_each(pages).items():
        # A gap would make several fields of them, and an overlap would be darker.
        assert len(blocks) == 1, (high, start)
        assert blocks[0].height == 3 * round(high), (high, start)


def test_text_after_a_small_box_or_a_stripe_leaves_a_half_cell_free() -> None:
    """The signing sheet of Forge lists the words before their box, other pages after it."""
    pages = {}
    for wide, gap in product((1, 2), (0, 0.4, 1)):
        boxes = [_half_cells(6, 12, wide, wide), _half_cells(6, 20, wide, 8)]
        lines = [_half_cells(6 + wide + gap, y, 20, 1, kind="words", line=1) for y in (12, 23)]
        pages[wide, gap, "words first"] = lines + boxes
        pages[wide, gap, "boxes first"] = boxes + lines
    for case, blocks in _blocks_of_each(pages).items():
        wide, gap, _ = case
        text = [block for block in blocks if block.width > 2]
        assert len(blocks) == 4, case
        assert [block.x for block in text] == [6 + wide + 1] * 2, case
        # It ends where it is printed.
        assert {block.right for block in text} == {round(6 + wide + gap) + 20}, case


def test_short_text_against_a_small_box_starts_later_and_stays_a_line() -> None:
    """One half cell of it would be a dot."""
    widths = {2: 2, 3: 2, 4: 3, 12: 11}
    box = _half_cells(6, 12, 2, 2)
    pages = {
        printed: [box, _half_cells(8, 12, printed, 1, kind="words", line=1)] for printed in widths
    }
    for printed, (square, text) in _blocks_of_each(pages).items():
        assert (square.x, square.right) == (6, 8), printed
        assert (text.x, text.width) == (9, widths[printed]), printed


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_the_long_text_of_a_sheet_is_seen(design: str, paper: str) -> None:
    """Ledger prints it from the same place on as the stripe beside it."""
    page, widths = _sketch(design, "sheet", paper=paper), (26, 40, 60)
    text = max(_texts(page), key=lambda mark: mark.width * mark.height)
    assert all(_text_lines(page, [text], widths))


def test_a_heading_that_runs_into_the_first_box_of_a_list_gives_way_to_the_list() -> None:
    tops = (13, 18, 23)
    pages = {
        heading: [
            _half_cells(6, heading, 20, 1, kind="words", line=1),
            *(_half_cells(6, top, 2, 2) for top in tops),
            *(_half_cells(10, top, 15, 1, kind="words", line=1) for top in tops),
        ]
        for heading in (12, 13, 14)
    }
    for heading, blocks in _blocks_of_each(pages).items():
        assert [(block.y, block.width) for block in blocks] == [
            (top, wide) for top in tops for wide in (2, 15)
        ], heading


def test_text_right_below_a_small_box_stays() -> None:
    """Such a box is no row of a list, but a sign above its text."""
    box, text = _blocks(_half_cells(6, 12, 2, 2), _half_cells(6, 14, 20, 1, kind="words", line=1))
    assert (box.bottom, text.y, text.width) == (14, 14, 20)


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_each_of_the_numbered_steps_has_its_text(paper: str) -> None:
    """Their heading is printed right above the first one."""
    page = _sketch("sentinel", paper=paper)
    assert page.ink is not None
    boxes = [
        mark
        for mark in page.marks
        if mark.kind == "fill" and mark.colour == page.ink and 0.025 < mark.width < 0.05
    ]
    steps = [
        mark
        for mark in _texts(page)
        if any(box.x + box.width < mark.x < 0.2 and mark.y == box.y for box in boxes)
    ]
    assert len(boxes) == len(steps) == 4
    # On a narrower page the boxes are too small to be seen.
    widths = range(27, 61)
    lines = _text_lines(page, steps, widths)
    assert {
        width: len(each) for width, each in zip(widths, lines, strict=True) if len(each) != 4
    } == {}


def test_no_text_is_drawn_on_the_last_half_cell_of_a_paper() -> None:
    """There it reads as the edge of the paper."""
    end = _rows_of(_sketch("archive"), 50)
    drawn = _blocks_of_each(
        {y: [_half_cells(6, y, 30, 1, kind="words", line=1)] for y in (end - 2, end - 1)}
    )
    assert [block.y for block in drawn[end - 2]] == [end - 2]
    assert not drawn[end - 1]


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_the_footer_of_a_design_is_not_on_the_edge_of_the_paper(design: str, paper: str) -> None:
    page, widths = _sketch(design, "guide", paper=paper), WIDTHS[:5]
    on_edge = {
        width
        for width, found in zip(widths, _find(page, _texts(page), widths), strict=True)
        if any(y == _rows_of(page, width) - 1 for _, y in found.cells)
    }
    assert not on_edge


def test_a_pale_box_or_line_is_left_out() -> None:
    are_seen = {
        ("#f8f7f5", 10): False,
        # The paper is white. These two are on both sides of the least difference that is drawn.
        ("#f3f3f3", 10): False,
        ("#f1f1f1", 10): True,
        # What is seen as a box can still be too pale for a line.
        ("#e5e7eb", 10): True,
        ("#e5e7eb", 2): True,
        ("#e5e7eb", 1): False,
        ("#000000", 1): True,
        ("#000000", 0.1): True,
    }
    drawn = _blocks_of_each(
        {
            (colour, height): [_half_cells(5, 20, 30, height, colour=colour)]
            for colour, height in are_seen
        }
    )
    assert {case: bool(blocks) for case, blocks in drawn.items()} == are_seen


def test_a_pale_frame_is_left_out() -> None:
    drawn = _blocks_of_each(
        {
            colour: [_half_cells(5, 20, 30, 20, kind="frame", colour=colour)]
            for colour in ("#e5e7eb", "#000000")
        }
    )
    assert not drawn["#e5e7eb"]
    assert drawn["#000000"]


@pytest.mark.parametrize(
    ("design", "kind", "paper"),
    [("forge", "backup", "A5"), ("sentinel", "signing_sheet", "A4")],
)
def test_a_panel_is_seen_at_every_width(design: str, kind: DocumentKind, paper: str) -> None:
    """It is a little darker than the paper, and its edges are rounded another way at each width."""
    page = _sketch(design, kind, paper=paper)
    assert page.paper is not None
    # From here on it is at least three half cells high.
    widths = range(28, 61)
    (panel,) = [
        mark
        for mark in page.marks
        if mark.kind == "fill"
        and mark.width > 0.8
        and mark.height * _rows_of(page, 28) > 2.5
        and TOLD_APART < _apart(mark.colour, page.paper) < 2 * TOLD_APART
    ]
    found = _find(page, [panel], widths)
    assert [width for width, each in zip(widths, found, strict=True) if not each.cells] == []


def test_a_pale_panel_is_seen_wherever_its_edges_are() -> None:
    """The paper is white. The panel is only just dark enough to be told from it."""
    pages = {
        (high, top): [_half_cells(5, top, 30, high, colour="#f2f2f2")]
        for high, top in product((2.6, 3, 3.4, 4.5), (20, 20.2, 20.4, 20.6, 20.8))
    }
    assert [case for case, blocks in _blocks_of_each(pages).items() if not blocks] == []


def _draw_fans(asked: Iterable[tuple[Fan, tuple[int, int]]]) -> list[Drawing]:
    """Draw the papers of Home in one app, each fan in a room of its own size."""
    views = []
    for fan, size in asked:
        view = PageFan()
        view.fan = fan
        views.append((view, size))
    return draw_together(views)


@pytest.mark.parametrize("design", DESIGNS)
def test_the_second_of_two_equal_pages_shows_all_that_the_first_one_does(design: str) -> None:
    """It lies further back, so all its colours are a little darker."""
    kinds: tuple[DocumentKind, ...] = ("kit", "inventory", "sheet", "backup")
    cases = list(product(kinds, ((58, 28), (78, 34), (90, 42))))
    fans = [(Fan("kit", (Paper(_sketch(design, kind), ""),) * 2), size) for kind, size in cases]
    for (kind, size), picture in zip(cases, _draw_fans(fans), strict=True):
        first, second = (
            _off_the_paper([row[part] for row in picture.halves])
            for part in (slice(size[0] // 2), slice(size[0] // 2, None))
        )
        assert first == second, (kind, size)
        assert first, (kind, size)


def _off_the_paper(halves: Sequence[Sequence[str]]) -> set[Cell]:
    """The half cells of the only paper here that have another colour than the paper."""
    colours = Counter(colour for row in halves for colour in row if colour != halves[0][0])
    ((paper, _),) = colours.most_common(1)
    rows = [y for y, row in enumerate(halves) if paper in row]
    columns = [x for x, column in enumerate(zip(*halves, strict=True)) if paper in column]
    return {
        (x - columns[0], y - rows[0])
        for y in range(rows[0], rows[-1] + 1)
        for x in range(columns[0], columns[-1] + 1)
        if halves[y][x] != paper
    }


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_nothing_can_hardly_be_told_from_the_paper(design: str, paper: str) -> None:
    sketches = {(_sketch(design, kind, n, paper), kind) for kind in KINDS for n in (1, 2, 3)}
    # Of some documents no page of this number has marks.
    pages = [(page, kind) for page, kind in sketches if page.marks]
    asked = [Asked(page, width, kind) for page, kind in pages for width in (*WIDTHS, 80, 100)]
    pale = set()
    for each, picture in zip(asked, _draw(asked), strict=True):
        assert each.page.paper is not None
        for colour in _beside_paper(picture, each.page.paper):
            if _apart(colour, each.page.paper) < HARDLY_SEEN:
                pale.add((each.kind, each.page.page_number, each.width, colour))
    assert not pale


def _beside_paper(picture: Drawing, paper: str) -> set[str]:
    """The colours that have paper next to them."""
    halves = picture.halves
    pairs = {pair for row in halves for pair in pairwise(row)}
    pairs |= {pair for one, other in pairwise(halves) for pair in zip(one, other, strict=True)}
    return {colour for pair in pairs if paper in pair for colour in pair if colour != paper}


def _apart(one: str, other: str) -> int:
    """How much two colours differ at most in red, green or blue, of 255."""
    return max(
        abs(a - b) for a, b in zip(Color.parse(one).rgb, Color.parse(other).rgb, strict=True)
    )


# The title and the last line


def _struck_through(asked: list[Asked]) -> set[tuple[DocumentKind, int, int]]:
    """The pages with more than paper or a card behind the title or right beside it."""
    pictures, bare = _draw_apart(asked, map(_only_cards_of, asked))
    struck = set()
    for each, picture, cards in zip(asked, pictures, bare, strict=True):
        (title,) = _titles(picture, each.page)
        around = title.grow((0, 1, 0, 1))
        if _colours_in(picture, around) != _colours_in(cards, around):
            struck.add((each.kind, each.page.page_number, each.width))
    return struck


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", DESIGNS)
def test_nothing_goes_through_the_title(design: str, paper: str) -> None:
    asked = [
        Asked(page, width, kind)
        for kind in KINDS
        for number in (1, 2)
        if (page := _sketch(design, kind, number, paper)).marks
        for width in WIDTHS
    ]
    assert not _struck_through(asked)


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", DESIGNS)
def test_nothing_goes_through_the_title_of_the_last_page_of_a_kit(design: str, paper: str) -> None:
    """It is a page of instructions, and its design prints no title where this one stands."""
    page = _sketch(design, "kit", 3, paper)
    assert page.title == "RECOVERY KIT" and not page.codes
    assert not _struck_through([Asked(page, width, "kit") for width in WIDTHS])


@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("kind", ["backup", "kit"])
@pytest.mark.parametrize("design", DESIGNS)
def test_no_code_stands_in_the_line_of_the_title(
    design: str, kind: DocumentKind, paper: str
) -> None:
    page = _sketch(design, kind, paper=paper)
    pictures = _draw(Asked(page, width, kind) for width in WIDTHS)
    too_high = set()
    for width, picture in zip(WIDTHS, pictures, strict=True):
        (title,) = _titles(picture, page)
        if min(code.y for code in _codes(picture, page)) < title.bottom:
            too_high.add(width)
    assert not too_high


@pytest.mark.parametrize("design", DESIGNS)
def test_the_long_title_of_a_new_sheet_stays_clear_on_three_small_papers(design: str) -> None:
    page = page_sketch(design, "A4", NEW_SHEET, 1, 1)
    picture, cards = _draw_fans(
        [
            (Fan("replace", (Paper(shown, "SHEET"),) * 3), (85, 30))
            for shown in (page, _with_only_cards(page, 25))
        ]
    )
    titles = _titles(picture, page)
    assert len(titles) == 3
    # It takes most of the 25 columns, so that whatever is printed beside it is close.
    assert all(title.width >= 17 for title in titles)
    for title in titles:
        around = title.grow((0, 1, 0, 1))
        assert _colours_in(picture, around) == _colours_in(cards, around)


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("design", DESIGNS)
def test_the_page_number_has_the_last_line_for_itself(design: str, number: int) -> None:
    pages = [(_sketch(design, kind, number), kind) for kind in KINDS]
    asked = [
        Asked(page, width, kind, numbered=True)
        for page, kind in pages
        if page.marks
        for width in WIDTHS
    ]
    for each, picture in zip(asked, _draw(asked), strict=True):
        assert picture.letters[-1].strip() == "PAGE 1 / 1"
        # Half a line above it is free too.
        assert {colour for row in picture.halves[-3:] for colour in row} == {each.page.paper}


@pytest.mark.parametrize("design", DESIGNS)
def test_a_page_without_a_number_keeps_the_footer_of_its_design(design: str) -> None:
    page = _sketch(design)
    # On papers of this size the footers of all designs reach the last line.
    for picture in _draw(Asked(page, width) for width in (22, 24, 26)):
        assert not picture.letters[-1].strip()
        assert {colour for row in picture.halves[-3:] for colour in row} > {page.paper}


# When a page is drawn like this, and what else is on it


@pytest.mark.parametrize("design", DESIGNS)
def test_a_narrow_page_is_drawn_as_a_plain_one(design: str) -> None:
    page = _sketch(design)
    assert page.marks
    widths = (12, WIDE - 1, WIDE, 40)
    printed, plain = _draw_apart(
        *([Asked(each, width) for width in widths] for each in (page, replace(page, marks=())))
    )
    are_plain = [one == other for one, other in zip(printed, plain, strict=True)]
    assert are_plain == [True, True, False, False]


SHEETS = tuple(Paper(_sketch("sentinel", "sheet"), f"SHARD {number}") for number in (2, 3))
MAIN, GUIDE = Paper(_sketch("sentinel"), "MAIN"), Paper(_sketch("sentinel", "guide"), "RECOVERY")


def _first_paper(page: PageSketch) -> SetupPicture:
    return Fan("backup", (Paper(page, "MAIN"), GUIDE, *SHEETS))


def _paper_beside(page: PageSketch) -> SetupPicture:
    return Fan("backup", (MAIN, Paper(page, "RECOVERY"), *SHEETS))


def _sheet_beside(page: PageSketch) -> SetupPicture:
    return SheetRow(MAIN, (Paper(page, "SHARD 1"), *SHEETS), 2)


def _show(asked: Iterable[tuple[SetupPicture, int]]) -> list[Drawing]:
    """Draw papers of the first setup in one app. The largest of each has the given width."""
    views = []
    for picture, unit in asked:
        view = SetupPapers()
        view.picture = picture
        # The papers of a new backup are 1.66 times as wide together, and 5 columns stay free.
        views.append((view, (5 + ceil(1.66 * unit), unit + 5)))
    return draw_together(views)


# How a paper is shown, which one it is, how wide the largest paper is, how wide this one is then,
# and whether it is drawn as it is printed.
_SHOWN: tuple[tuple[Callable[[PageSketch], SetupPicture], DocumentKind, int, int, bool], ...] = (
    (_first_paper, "backup", WIDE - 1, WIDE - 1, False),
    (_first_paper, "backup", WIDE, WIDE, True),
    (_paper_beside, "guide", 60, 28, False),
    (_paper_beside, "guide", 85, WIDE_BESIDE - 1, False),
    (_paper_beside, "guide", 86, WIDE_BESIDE, True),
    (_sheet_beside, "sheet", 60, 30, False),
    (_sheet_beside, "sheet", 78, WIDE_BESIDE - 1, False),
    (_sheet_beside, "sheet", 80, WIDE_BESIDE, True),
)


@pytest.mark.parametrize("design", DESIGNS)
def test_a_paper_beside_the_large_one_is_drawn_as_a_plain_one_for_longer(design: str) -> None:
    asked = []
    for show, kind, unit, _, _ in _SHOWN:
        page = _sketch(design, kind)
        assert page.marks
        shown = (page, replace(page, marks=()), *(replace(page, paper=each) for each in PAINTS))
        asked += [(show(each), unit) for each in shown]
    pictures = iter(_show(asked))
    for _, kind, unit, columns, is_printed in _SHOWN:
        printed, plain, *painted = islice(pictures, 2 + len(PAINTS))
        assert (printed != plain) == is_printed, (kind, unit)
        # Only the paper itself changes with its colour.
        changed = {
            x
            for one, other in zip(*(picture.halves for picture in painted), strict=True)
            for x, pair in enumerate(zip(one, other, strict=True))
            if len(set(pair)) > 1
        }
        assert len(changed) == columns, (kind, unit)


@pytest.mark.parametrize("arrangement", ["backup", "restore", "add_files", "rebuild"])
def test_the_small_papers_on_home_are_drawn_as_plain_ones(arrangement: Arrangement) -> None:
    """In a large window they have 28 columns or fewer. The large paper shows its print."""
    sheet = _sketch("sentinel", "sheet")

    def fan(*, large: bool, small: bool) -> Fan:
        place = {"add_files": 2}.get(arrangement, 0)
        papers = [
            Paper(sheet if keeps else replace(sheet, marks=()), "SHARD")
            for keeps in (large if at == place else small for at in range(3))
        ]
        return Fan(arrangement, tuple(papers))

    all_printed, large_printed, none_printed = _draw_fans(
        [
            (fan(large=large, small=small), (100, 50))
            for large, small in ((True, True), (True, False), (False, False))
        ]
    )
    assert all_printed == large_printed != none_printed


def test_a_page_without_marks_is_drawn_as_a_plain_one_at_any_width() -> None:
    """A plain page has its title in one place, wherever the design prints it."""
    widths = (WIDE - 1, *WIDTHS)
    page = replace(_sketch("ledger"), marks=())
    moved = replace(page, title_at=(0.4, 0.4))
    pictures = _draw_apart(*([Asked(each, width) for width in widths] for each in (page, moved)))
    for width, one, other in zip(widths, *pictures, strict=True):
        assert one == other, width


def _numbered_boxes(picture: Drawing, page: PageSketch) -> list[Region]:
    """The boxes with the numbers of the steps on the first page of Sentinel."""
    width, rows = len(picture.halves[0]), len(picture.halves)
    printed = [
        mark
        for mark in page.marks
        if mark.kind == "fill" and mark.colour == page.ink and 0.025 < mark.width < 0.05
    ]
    assert len(printed) == 4
    places = [(mark.x * width, mark.y * rows) for mark in printed]
    most = printed[0].width * width + 1
    return [
        block
        for block in _blocks_of(picture, page)
        if block.width < most
        and any(abs(block.x - x) <= 1 and abs(block.y - y) <= 1.75 for x, y in places)
    ]


@pytest.mark.parametrize("paper", ["A4", "Letter"])
def test_the_numbered_boxes_are_equal_squares_with_one_step(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    # On a narrower page they are too small to be seen.
    widths = [width for width in EVERY_WIDTH if width >= 27]
    uneven = {}
    for width, picture in zip(widths, _draw(Asked(page, each) for each in widths), strict=True):
        boxes = _numbered_boxes(picture, page)
        sides = {side for box in boxes for side in box.size}
        steps = {below.y - above.y for above, below in pairwise(boxes)}
        if not (len(boxes) == 4 and len(sides) == len(steps) == 1 and max(sides) <= 4):
            uneven[width] = boxes
    assert not uneven


def test_a_small_box_with_a_number_is_a_grey_dot() -> None:
    page, widths = _sketch("sentinel"), (31, 40, 46, 60)
    assert page.paper is not None and page.ink is not None
    paper, ink = Color.parse(page.paper), Color.parse(page.ink)
    for width, picture in zip(widths, _draw(Asked(page, each) for each in widths), strict=True):
        boxes = _numbered_boxes(picture, page)
        # The steps on the first page.
        assert len(boxes) == 4, width
        for box in boxes:
            ((colour,),) = {tuple({c for row in _colours_in(picture, box) for c in row})}
            brightness = Color.parse(colour).brightness
            assert ink.brightness + 0.2 < brightness < paper.brightness - 0.2, width
        assert page.ink not in picture.colours(), width


@pytest.mark.parametrize("design", DESIGNS)
def test_a_printed_sheet_shows_the_place_of_the_passphrase_and_its_number(design: str) -> None:
    sheet = _sketch(design, "sheet")
    with_it = [
        Asked(sheet, width, "sheet", numbered=True, holds_passphrase=True) for width in WIDTHS
    ]
    pictures, without, plain = _draw_apart(
        with_it,
        [replace(each, holds_passphrase=False) for each in with_it],
        [replace(each, page=replace(sheet, marks=())) for each in with_it],
    )
    for picture, bare, simple in zip(pictures, without, plain, strict=True):
        assert picture != simple
        (line,) = [y for y, words in enumerate(picture.letters) if "PASSPHRASE" in words]
        ground = picture.halves[2 * line][picture.letters[line].index("PASSPHRASE")]
        assert ground not in bare.colours()
        # Its place is a block that ends above the number.
        block = [y for y, row in enumerate(picture.halves) if ground in row]
        assert block == list(range(2 * line, 2 * line + 8))
        assert block[-1] < len(picture.halves) - 2
        assert picture.letters[-1].strip() == "PAGE 1 / 1"


@pytest.mark.parametrize("paper", ["A4", "Letter", "A5"])
@pytest.mark.parametrize("design", DESIGNS)
def test_every_page_of_every_document_can_be_drawn(design: str, paper: str) -> None:
    asked = [
        Asked(_sketch(design, kind, number, paper), width, kind)
        for kind in KINDS
        for number in (1, 2, 3)
        for width in (22, 26, 40, 60)
    ]
    for each, picture in zip(asked, _draw(asked), strict=True):
        assert {len(row) for row in picture.halves} == {each.width}
        assert len(picture.halves) == _rows_of(each.page, each.width)
        assert len(_titles(picture, each.page)) == 1


# A page that is too narrow to be drawn as it is printed


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_the_codes_in_a_row_of_a_plain_page_have_one_step(design: str, paper: str) -> None:
    page = replace(_sketch(design, paper=paper), marks=())
    widths = range(10, 41)
    uneven, whole = {}, 0
    for width, picture in zip(widths, _draw(Asked(page, each) for each in widths), strict=True):
        codes = _codes(picture, page)
        # On a narrow page some of them have no room.
        whole += len(codes) == len(page.codes)
        for same in {(code.y, code.width) for code in codes}:
            lefts = sorted(code.x for code in codes if (code.y, code.width) == same)
            if len({after - before for before, after in pairwise(lefts)}) > 1:
                uneven[width] = lefts
    assert not uneven
    assert whole > 20


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("kind", ["sheet", "signing_sheet"])
@pytest.mark.parametrize("design", DESIGNS)
def test_the_only_code_of_a_tiny_paper_is_no_blot(
    design: str, kind: DocumentKind, paper: str
) -> None:
    page = _sketch(design, kind, paper=paper)
    # Below its name a narrower paper has no room for a code of this size.
    pictures = _draw(Asked(page, width, kind) for width in (9, 10, 11, 12))
    sides = [code.width for picture in pictures for code in _codes(picture, page)]
    assert len(sides) == len(pictures)
    assert min(sides) >= 4
