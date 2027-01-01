"""Pages that are drawn as their design prints them, read from the cells they paint."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import chain, combinations, pairwise, product
from typing import TypeAlias, get_args

import pytest
from textual.color import Color
from textual.geometry import Region

from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.pictures.fan import (
    Arrangement,
    Fan,
    PageFan,
    Paper,
)
from ethernity.app.desk.pictures.page import Look, PageDrawing, PassphraseLook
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
from tests.support.cells import FEW_CODES, Drawing, draw_together, shades
from tests.support.samples import DESIGNS

# From this many columns on a page is drawn as it is printed.
WIDE = 22
# Pages from the narrowest one to one that fills a large window.
WIDTHS = (WIDE, 24, 26, 31, 40, 46, 60)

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

Cell: TypeAlias = tuple[int, int]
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


LOOK = Look(*map(Color.parse, ("#0e1017", "#f2efe8", "#1d1f27", "#7a819b")))
WARNING = PassphraseLook(Color.parse("#ff9a6c"), LOOK.ink)


@dataclass(frozen=True)
class PaintedPage(Drawing):
    halves: list[list[str]]
    letters: list[str]
    codes: tuple[Region, ...]


@lru_cache(maxsize=256)
def _hex(colour: Color) -> str:
    return colour.hex.lower()


def paint(
    page: PageSketch,
    width: int,
    kind: DocumentKind = "backup",
    *,
    numbered: bool = False,
    passphrase: bool = False,
) -> PaintedPage:
    """Read the actual half cells at the positions reported to the scanner."""
    canvas = Canvas(width, _rows_of(page, width) // 2, LOOK.ground)
    codes = PageDrawing(canvas, canvas.area, 0, LOOK).draw(
        page,
        "NAME",
        0,
        kind=kind,
        number=("PAGE 1 / 1",) if numbered else (),
        passphrase=WARNING if passphrase else None,
    )
    halves = [[_hex(colour) for colour in row] for row in canvas.halves]
    letters = [strip.text.replace("▀", " ") for strip in canvas.strips()]
    picture = PaintedPage(halves, letters, codes)
    if codes:
        tile, _, corner = shades(page)
        for code in codes:
            assert canvas.area.contains_region(code)
            seen = set(chain.from_iterable(_colours_in(picture, code)))
            assert corner in seen and (tile in seen or code.width < 3), (
                page.title,
                width,
                code,
                seen,
            )
    return picture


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


# The codes


TWELVE_CODES = ("archive", "ledger", "maritime")


def _assert_even_grid(codes: Sequence[Region], *, twelve: bool = False) -> None:
    assert len({side for code in codes for side in code.size}) == 1
    columns = sorted({code.x for code in codes})
    rows = sorted({code.y for code in codes})
    if twelve:
        assert len(codes) == len(columns) * len(rows) == 12
        assert len(columns) > 1 and len(rows) > 1
    for positions in (columns, rows):
        assert len({b - a for a, b in pairwise(positions)}) <= 1


def _have_rows_and_columns(page: PageSketch) -> bool:
    columns, rows, sizes = (
        {round(getattr(code, name), 3) for code in page.codes} for name in ("x", "y", "width")
    )
    return len(columns) > 1 and len(rows) > 1 and len(sizes) == 1


def _assert_clear_edges(
    picture: Drawing, cards: Drawing, page: PageSketch, codes: Sequence[Region]
) -> None:
    inks = set(shades(page))
    for code in codes:
        for edge in _edges_around(code):
            beside = _colours_in(picture, edge)
            assert not {colour for row in beside for colour in row} & inks, edge
            assert beside == _colours_in(cards, edge), edge


def _edges_around(code: Region) -> list[Region]:
    """The half cells right above, below and on both sides of a code."""
    x, y, width, height = code
    return [
        Region(x, y - 1, width, 1),
        Region(x, code.bottom, width, 1),
        Region(x - 1, y, 1, height),
        Region(code.right, y, 1, height),
    ]


def test_the_corners_and_dots_of_a_code_follow_its_size() -> None:
    sheet = replace(_sketch("archive", "sheet"), marks=(UNSEEN,))
    _, dot, corner = shades(sheet)
    for side in (3, 4, 5, 6, 7, 8, 9, 13, 14, 30):
        slot = replace(sheet.codes[0], x=0.2, y=0.3, width=side / 60)
        picture = paint(replace(sheet, codes=(slot,)), 60)
        (square,) = picture.codes
        assert square.size == (side, side)
        sign = _colours_in(picture, square)
        wide = next((i for i, colour in enumerate(sign[0]) if colour != corner), side)
        assert wide == (1 if side < 5 else 2 if side < 7 else 3 if side < 14 else 5), side
        if wide >= 3:
            assert sign[1][0] == sign[1][wide - 1] == corner
            assert corner not in sign[1][1 : wide - 1]
        assert any(dot in row for row in sign) == (side >= DOTS_FROM), side


def test_a_full_page_has_fewer_and_fainter_dots() -> None:
    full = _sketch("archive")
    few = replace(full, codes=full.codes[:FEW_CODES])
    assert Color.parse(shades(few)[1]).brightness < Color.parse(shades(full)[1]).brightness
    for width in (30, 40, 100):
        shares = []
        for page in (few, full):
            picture = paint(page, width)
            tile, dot, _ = shades(page)
            assert len(picture.codes) == len(page.codes)
            counts = Counter()
            for code in picture.codes:
                colours = list(chain.from_iterable(_colours_in(picture, code)))
                assert (dot in colours) == (code.width >= DOTS_FROM) == (width >= 40)
                counts.update(colours)
            shares.append(counts[dot] / (counts[dot] + counts[tile]))
        if width >= 40:
            assert shares[0] > shares[1] > 0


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


def _changes(
    page: PageSketch, wanted: Collection[Mark], width: int
) -> tuple[tuple[Region, ...], set[Cell]]:
    """Compare visible ink to the same layout with selected marks made invisible."""
    assert page.paper and wanted

    def show(suppress: Collection[Mark]) -> PaintedPage:
        marks = tuple(replace(m, colour=page.paper) if m in suppress else m for m in page.marks)
        return paint(replace(page, marks=marks), width)

    frames = {m for m in page.marks if m.kind == "frame"}
    printed, bare = show(frames - set(wanted)), show(frames.union(wanted))
    changed = {
        (x, y)
        for y, row in enumerate(printed.halves)
        for x, colour in enumerate(row)
        if colour != bare.halves[y][x]
    }
    return printed.codes, changed


def _around(field: Collection[Cell]) -> Region:
    columns, rows = zip(*field, strict=True)
    left, top = min(columns), min(rows)
    return Region(left, top, max(columns) - left + 1, max(rows) - top + 1)


@pytest.mark.parametrize(
    "design,kind,paper",
    [
        ("sentinel", "backup", "A4"),
        ("sentinel", "sheet", "A4"),
        ("sentinel", "signing_sheet", "Letter"),
        ("archive", "sheet", "A4"),
        ("maritime", "signing_sheet", "Letter"),
        ("ledger", "sheet", "Letter"),
        ("forge", "sheet", "A4"),
    ],
)
def test_frames_keep_their_printed_margins_or_disappear_as_a_whole(
    design: str, kind: DocumentKind, paper: str
) -> None:
    page = _sketch(design, kind, paper=paper)
    code = page.codes[0]
    frames = _frames_around(page, code)
    assert frames and page.paper
    for frame in frames:
        pale = FRAME * _apart(frame.colour, page.paper) < TOLD_APART
        seen = False
        for width in (*WIDTHS, 80, 100):
            codes, ink = _changes(page, [frame], width)
            tile = max(codes, key=lambda tile: tile.width)
            assert tile.size == (round(code.width * width),) * 2
            printed = _printed_distances(code, frame, width, _rows_of(page, width))
            if pale:
                assert not ink
                continue
            if not ink:
                assert min(printed) < 1
                continue
            seen = True
            sides = _distances(_around(ink).union(tile), tile)
            assert all(abs(a - b) <= 0.6 for a, b in zip(sides, printed, strict=True)), (
                width,
                sides,
                printed,
            )
            for i, j in combinations(range(4), 2):
                if abs(printed[i] - printed[j]) < 0.1:
                    assert sides[i] == sides[j]
        assert seen != pale


@pytest.mark.parametrize("document", [_printed("sheet"), NEW_SHEET], ids=["sheet", "new-sheet"])
def test_ticks_on_a_sheet_are_symmetric(document: PrintedDocument) -> None:
    page = page_sketch("sentinel", "A4", document, 1, 1)
    ticks = [
        m
        for m in page.marks
        if m.kind == "fill" and m.colour == "#f2a20d" and m.width < 0.05 and m.y > 0.2
    ]
    assert len(ticks) == 8
    for width in (40, 60, 100):
        (code,), ink = _changes(page, ticks, width)
        assert ink == {(code.x + code.right - 1 - x, y) for x, y in ink}
        assert ink == {(x, code.y + code.bottom - 1 - y) for x, y in ink}
        if width == 100:
            assert ink


def test_sentinel_has_a_caption_and_four_corners_on_the_large_frame() -> None:
    page = _sketch("sentinel")
    code = page.codes[0]
    (frame,) = _frames_around(page, code)
    corners = [
        m for m in page.marks if m.kind == "fill" and m.colour == "#f2a20d" and m.width < 0.1
    ]
    assert len(corners) == 8
    caption = min(
        (m for m in _texts(page) if m.y > frame.y + frame.height and m.x > code.x),
        key=lambda m: m.y,
    )
    for width in (40, 60, 100):
        around = _around(_changes(page, [frame], width)[1])
        _, drawn = _changes(page, corners, width)
        assert _around(drawn) == around
        assert all(
            (x, y) in drawn
            for x in (around.x, around.right - 1)
            for y in (around.y, around.bottom - 1)
        )
        assert _around(_changes(page, [caption], width)[1]).y > around.bottom


def test_single_rows_and_columns_keep_their_rules_and_cards() -> None:
    row = page_sketch("archive", "A4", PrintedDocument("backup", codes=2), 1, 1)
    assert len(row.codes) == 2 and row.codes[0].y == row.codes[1].y
    rule = max(
        (
            m
            for m in row.marks
            if m.kind == "fill" and m.width > 0.8 and m.height < 0.01 and m.y < row.codes[0].y
        ),
        key=lambda m: m.y,
    )
    page = _sketch("ledger")
    left = min(c.x for c in page.codes)
    column = replace(page, codes=tuple(c for c in page.codes if c.x - left < 0.01))
    cards = [
        m
        for m in column.marks
        if m.kind == "fill" and m.width < 0.5 and any(_holds(m, c) for c in column.codes)
    ]
    assert len(cards) == 4
    for width in (40, 60):
        line = _around(_changes(row, [rule], width)[1])
        assert line.height == 1 and abs(line.right - (rule.x + rule.width) * width) <= 1
        codes, drawn = _changes(column, cards, width)
        assert len(codes) == 4 and all((c.right, c.y) in drawn for c in codes)


def test_the_small_codes_of_sentinel_have_even_cards() -> None:
    page = _sketch("sentinel")
    cards = [_frames_around(page, c)[0] for c in page.codes[1:]]
    for width in (60, 80, 100):
        (_, *small), ink = _changes(page, cards, width)
        assert len({(code.y, *code.size) for code in small}) == 1
        assert len({b.x - a.x for a, b in pairwise(small)}) == 1
        boxes = [_around(field) for field in _fields(dict.fromkeys(ink, "card"))]
        assert len(boxes) == len(small) == len(cards)
        assert len(set(map(_distances, boxes, small))) == 1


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
    return (code.y - max(ends, default=0)) * _rows_of(page, width)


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
    page = replace(_sketch("archive"), codes=(), marks=tuple(marks))
    return _blocks_of(paint(page, 50), page)


def _blocks_of(picture: Drawing, page: PageSketch) -> list[Region]:
    """What is on a page, each field of one colour by itself."""
    cells = {
        (x, y): colour
        for y, row in enumerate(picture.halves)
        for x, colour in enumerate(row)
        if colour != page.paper
    }
    return [_block(field) for field in _fields(cells)]


def test_the_same_small_squares_are_the_same_squares_everywhere() -> None:
    starts = [5 + 7.3 * place for place in range(6)]
    for side in (0.9, 1.4, 1.5, 1.6, 2.2, 2.5, 2.9):
        blocks = _blocks(*(_half_cells(at, at + 5, side, side) for at in starts))
        assert len(blocks) == len(starts), side
        assert {size for block in blocks for size in block.size} == {round(side)}


def _row(x: float, y: float, width: float) -> Mark:
    return _half_cells(x, y, width, 1, kind="words", line=1)


def test_the_rows_of_a_short_list_have_one_step() -> None:
    # Three and four rows align even if the first row starts between half cells.
    for count, step, start in ((3, 3.3, 12), (4, 3.56, 12.3), (4, 4.53, 12.45), (3, 9.54, 12.8)):
        blocks = _blocks(*(_row(6, start + place * step, 30) for place in range(count)))
        assert len(blocks) == count
        assert {b.y - a.y for a, b in pairwise(blocks)} == {round(step)}


def test_the_rows_of_a_long_list_stay_where_they_are_printed() -> None:
    printed = [12 + 3.4 * place for place in range(12)]
    rows = [_row(6, y, 30) for y in printed]
    tops = [block.y for block in _blocks(*rows)]
    assert all(abs(top - y) <= 0.5 for top, y in zip(tops, printed, strict=True))


def test_the_text_of_every_row_of_a_list_is_as_far_below_the_box_of_its_row() -> None:
    """The text of a row can have more lines than that of the others."""
    for case in ((5.3, 0, 12), (5.7, 0.4, 12.3), (6.4, 0.8, 12.45), (5.3, 1.3, 12.8)):
        step, below, start = case
        tops = [start + place * step for place in range(3)]
        boxes = [_half_cells(6, top, 2, 2) for top in tops]
        text = [
            _half_cells(12, top + below, 20, 2 * lines, kind="words", line=2)
            for top, lines in zip(tops, (1, 2, 1), strict=True)
        ]
        blocks = _blocks(*boxes, *text)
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
    texts = [_row(10, top, 20) for top in tops]
    alone = _blocks(*boxes, *texts)
    assert [block.y for block in alone] == [top for top in (12, 17, 22, 27) for _ in range(2)]
    for heading in (10.9, 11.16, 11.4):
        blocks = _blocks(_row(6, heading, 14), *boxes, *texts)
        assert [(block.y, block.width) for block in blocks] == [
            (11, 14),
            *((top, wide) for top in drawn for wide in (1, 20)),
        ], heading


def test_all_the_text_of_a_row_goes_with_its_row() -> None:
    """Two of the rows have a second text, which is too few for a list of its own."""
    for case in ((5.3, 12), (5.7, 12.45), (6.4, 12.8)):
        step, start = case
        tops = [start + place * step for place in range(3)]
        blocks = _blocks(
            *(_half_cells(6, top, 2, 2) for top in tops),
            *(_row(12, top, 10) for top in tops),
            *(_row(28, top + 2.4, 6) for top in tops[:2]),
        )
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
        [_around(field) for field in _fields(dict.fromkeys(cells, "text"))]
        for _, cells in (_changes(page, words, width) for width in widths)
    ]


def test_a_list_stays_where_it_is_printed_when_one_step_would_hide_a_line_beside_it() -> None:
    rows = [_row(6, y, 30) for y in (12, 15.4, 18.8)]
    # A half cell is free between this one and where the rows above and below it are printed.
    beside = _row(8, 17, 20)
    assert [block.y for block in _blocks(*rows)] == [12, 15, 18]
    assert [block.y for block in _blocks(*rows, beside)] == [12, 15, 17, 19]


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
    for printed in ((12, 16.4, 22), (12.4, 18, 22.4), (12, 15, 18.6, 22)):
        blocks = _blocks(*(_row(6, y, 30) for y in printed))
        assert [block.y for block in blocks] == [round(y) for y in printed]


def test_rows_that_touch_in_print_touch_here_and_do_not_overlap() -> None:
    for high, start in ((4.4, 12.0), (4.6, 12.3), (5.4, 12.45), (5.6, 12.8)):
        blocks = _blocks(*(_half_cells(6, start + place * high, 30, high) for place in range(3)))
        # A gap would make several fields of them, and an overlap would be darker.
        assert len(blocks) == 1, (high, start)
        assert blocks[0].height == 3 * round(high), (high, start)


def test_text_after_a_small_box_or_a_stripe_leaves_a_half_cell_free() -> None:
    """The signing sheet of Forge lists the words before their box, other pages after it."""
    for wide, gap in product((1, 2), (0, 0.4, 1)):
        boxes = [_half_cells(6, 12, wide, wide), _half_cells(6, 20, wide, 8)]
        lines = [_row(6 + wide + gap, y, 20) for y in (12, 23)]
        blocks = _blocks(*boxes, *lines)
        assert _blocks(*lines, *boxes) == blocks
        assert len(blocks) == 4
        text = [block for block in blocks if block.width > 2]
        assert [block.x for block in text] == [6 + wide + 1] * 2
        assert {block.right for block in text} == {round(6 + wide + gap) + 20}


def test_short_text_against_a_small_box_starts_later_and_stays_a_line() -> None:
    """One half cell of it would be a dot."""
    widths = {2: 2, 3: 2, 4: 3, 12: 11}
    box = _half_cells(6, 12, 2, 2)
    for printed, expected in widths.items():
        square, text = _blocks(box, _row(8, 12, printed))
        assert (square.x, square.right) == (6, 8), printed
        assert (text.x, text.width) == (9, expected), printed


def test_a_heading_that_runs_into_the_first_box_of_a_list_gives_way_to_the_list() -> None:
    tops = (13, 18, 23)
    for heading in (12, 13, 14):
        blocks = _blocks(
            _row(6, heading, 20),
            *(_half_cells(6, top, 2, 2) for top in tops),
            *(_row(10, top, 15) for top in tops),
        )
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
    widths = (27, 28, 29, 30, 34, 41, 52, 60)
    lines = _text_lines(page, steps, widths)
    assert {
        width: len(each) for width, each in zip(widths, lines, strict=True) if len(each) != 4
    } == {}


def test_no_text_is_drawn_on_the_last_half_cell_of_a_paper() -> None:
    """There it reads as the edge of the paper."""
    end = _rows_of(_sketch("archive"), 50)
    (line,) = _blocks(_row(6, end - 2, 30))
    assert line.y == end - 2
    assert not _blocks(_row(6, end - 1, 30))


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
    for (colour, height), visible in are_seen.items():
        box = _half_cells(5, 20, 30, height, colour=colour)
        assert bool(_blocks(box)) == visible, (colour, height)


def test_a_pale_frame_is_left_out() -> None:
    frame = _half_cells(5, 20, 30, 20, kind="frame")
    assert _blocks(frame)
    assert not _blocks(replace(frame, colour="#e5e7eb"))


@pytest.mark.parametrize(
    ("design", "kind", "paper"),
    [("forge", "backup", "A5"), ("sentinel", "signing_sheet", "A4")],
)
def test_a_panel_is_seen_at_every_width(design: str, kind: DocumentKind, paper: str) -> None:
    """It is a little darker than the paper, and its edges are rounded another way at each width."""
    page = _sketch(design, kind, paper=paper)
    assert page.paper is not None
    # From here on it is at least three half cells high.
    (panel,) = [
        mark
        for mark in page.marks
        if mark.kind == "fill"
        and mark.width > 0.8
        and mark.height * _rows_of(page, 28) > 2.5
        and TOLD_APART < _apart(mark.colour, page.paper) < 2 * TOLD_APART
    ]
    for width in (28, 29, 30, 40, 60):
        assert _changes(page, [panel], width)[1]


def test_a_pale_panel_is_seen_wherever_its_edges_are() -> None:
    """The paper is white. The panel is only just dark enough to be told from it."""
    for high, top in ((2.6, 20.2), (3, 20.6), (3.4, 20.4), (4.5, 20.8)):
        assert _blocks(_half_cells(5, top, 30, high, colour="#f2f2f2"))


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


def _check_marks(page: PageSketch, width: int, kind: DocumentKind) -> None:
    words = _texts(page)
    if kind == "guide":
        _, ink = _changes(page, words, width)
        assert all(y < _rows_of(page, width) - 1 for _, y in ink)
    if (
        kind in ("sheet", "signing_sheet")
        or kind == "backup"
        and len(page.codes) > 1
        and len({round(c.width, 2) for c in page.codes}) > 1
    ):
        codes, ink = _changes(page, words, width)
        for printed, code in zip(page.codes, codes, strict=True):
            if len(codes) > 1 and printed == page.codes[0]:
                continue
            if _gap_above(page, printed, width) >= 0.5:
                assert all((x, code.y - 1) not in ink for x in range(code.x, code.right))
        if kind == "sheet":
            assert _changes(page, [max(words, key=lambda m: m.width * m.height)], width)[1]


def _check_grid(page: PageSketch, picture: PaintedPage) -> None:
    groups: dict[float, list[Region]] = {}
    for printed, code in zip(page.codes, picture.codes, strict=True):
        groups.setdefault(round(printed.width, 2), []).append(code)
    for group in groups.values():
        _assert_even_grid(group, twelve=len(group) == 12)


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_printed_pages(design: str, paper: str, subtests: pytest.Subtests) -> None:
    """Check all distinct pages at the first detailed width, a middle size and a large size."""
    if paper != "A5":
        last = _sketch(design, "kit", 3, paper)
        assert last.title == "RECOVERY KIT" and not last.codes
        assert _sketch(design, "backup", 1, paper).codes and _sketch(design, "kit", 1, paper).codes
    seen = set()
    for kind, n in product(KINDS, (1, 2, 3)):
        page = _sketch(design, kind, n, paper)
        layout = kind, replace(page, page_number=1)
        if layout in seen:
            continue
        seen.add(layout)
        with subtests.test(kind=kind, number=n):
            for width in (22, 26, 40, 60):
                picture = paint(page, width, kind)
                (title,) = _titles(picture, page)
                if page.marks:
                    assert page.paper
                    assert all(
                        _apart(c, page.paper) >= HARDLY_SEEN
                        for c in _beside_paper(picture, page.paper)
                    )
                if kind in ("kit", "backup") and n <= 2 and page.codes:
                    _check_grid(page, picture)
                if n == 1 and width in (26, 40, 60):
                    _check_marks(page, width, kind)
                if paper == "A5" or not page.marks:
                    continue
                twelve = n == 1 and kind == "backup" and design in TWELVE_CODES
                _check_clearance(page, width, kind, picture, title)
                if paper == "A4" or twelve:
                    _check_numbered(page, width, kind, twelve)


def _check_clearance(
    page: PageSketch, width: int, kind: DocumentKind, picture: PaintedPage, title: Region
) -> None:
    cards = paint(_with_only_cards(page, width), width, kind)
    around = title.grow((0, 1, 0, 1))
    assert _colours_in(picture, around) == _colours_in(cards, around)
    if kind in ("kit", "backup") and page.codes:
        if _have_rows_and_columns(page):
            _assert_clear_edges(picture, cards, page, picture.codes)
        assert min(c.y for c in picture.codes) >= title.bottom


def _check_numbered(page: PageSketch, width: int, kind: DocumentKind, twelve: bool) -> None:
    numbered = paint(page, width, kind, numbered=True)
    assert numbered.letters[-1].strip() == "PAGE 1 / 1"
    assert set(chain.from_iterable(numbered.halves[-3:])) == {page.paper}
    if twelve:
        assert len(page.codes) == 12
        _assert_even_grid(numbered.codes, twelve=True)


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


@pytest.mark.parametrize("design", DESIGNS)
def test_a_page_without_a_number_keeps_the_footer_of_its_design(design: str) -> None:
    page = _sketch(design)
    # On papers of this size the footers of all designs reach the last line.
    for width in (22, 24, 26):
        picture = paint(page, width)
        assert not picture.letters[-1].strip()
        assert {colour for row in picture.halves[-3:] for colour in row} > {page.paper}


# When a page is drawn like this, and what else is on it


@pytest.mark.parametrize("beside,limit", [(False, 22), (True, 40)])
def test_detail_needs_both_width_and_marks(beside: bool, limit: int) -> None:
    page = _sketch("sentinel")
    plain = replace(page, marks=())
    for width in (limit - 1, limit):
        canvases = []
        for shown in (page, plain, replace(plain, title_at=(0.4, 0.4))):
            canvas = Canvas(width, _rows_of(page, width) // 2, LOOK.ground)
            PageDrawing(canvas, canvas.area, 0, LOOK, beside=beside).draw(shown, "MAIN", 0)
            canvases.append(canvas.lines())
        printed, simple, moved = canvases
        assert simple == moved
        assert (printed != simple) == (width >= limit)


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
def test_numbered_steps_are_even_squares_and_small_ones_fade(paper: str) -> None:
    page = _sketch("sentinel", paper=paper)
    assert page.paper and page.ink
    for width in (27, 31, 40, 46, 60, 80, 100):
        picture = paint(page, width)
        boxes = _numbered_boxes(picture, page)
        assert len(boxes) == 4
        assert len({side for box in boxes for side in box.size}) == 1
        assert len({b.y - a.y for a, b in pairwise(boxes)}) == 1
        if width <= 60 and paper == "A4":
            assert page.ink not in picture.colours()
            for box in boxes:
                (colour,) = set(chain.from_iterable(_colours_in(picture, box)))
                assert (
                    Color.parse(page.ink).brightness + 0.2
                    < Color.parse(colour).brightness
                    < Color.parse(page.paper).brightness - 0.2
                )


@pytest.mark.parametrize("design", DESIGNS)
def test_a_printed_sheet_shows_the_place_of_the_passphrase_and_its_number(design: str) -> None:
    page = _sketch(design, "sheet")
    for width in (22, 40, 60):
        picture = paint(page, width, "sheet", numbered=True, passphrase=True)
        assert picture.letters[-1].strip() == "PAGE 1 / 1"
        (line,) = [y for y, words in enumerate(picture.letters) if "PASSPHRASE" in words]
        warning = WARNING.ground.hex.lower()
        assert [y for y, row in enumerate(picture.halves) if warning in row] == list(
            range(2 * line, len(picture.halves) - 2)
        )
        assert len(picture.halves) - 2 - 2 * line == 8
        assert warning not in paint(page, width, "sheet", numbered=True).colours()


@pytest.mark.parametrize(
    "design,paper",
    [
        ("archive", "A4"),
        ("maritime", "A5"),
        ("sentinel", "Letter"),
        ("ledger", "A4"),
        ("forge", "A5"),
    ],
)
def test_plain_pages_keep_even_rows_and_legible_shards(design: str, paper: str) -> None:
    page = replace(_sketch(design, paper=paper), marks=())
    for width in (10, 12, 13, 16, 21, 22, 32, 40):
        codes = paint(page, width).codes
        if width >= 22:
            assert len(codes) == len(page.codes)
        # Single dots on the tiniest pages have no tile to align.
        for same in {(code.y, code.width) for code in codes if code.width > 1}:
            lefts = sorted(code.x for code in codes if (code.y, code.width) == same)
            assert len({b - a for a, b in pairwise(lefts)}) <= 1
    # Width 13 starts reserving room for instructions under the code.
    for kind in ("sheet", "signing_sheet"):
        sheet = _sketch(design, kind, paper=paper)
        for width in range(9, 14):
            (code,) = paint(sheet, width, kind).codes
            assert code.width >= 4
