"""The page on New backup with the next ones behind it, read from the lines it draws."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Sequence
from dataclasses import replace
from functools import cache
from itertools import combinations, product

import pytest
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region

from ethernity.app.desk.pictures.fan import Fan, PageFan, Paper
from ethernity.app.desk.pictures.page import Document, PageView
from ethernity.app.desk.printing.page_sketch import (
    CodeSlot,
    PageSketch,
    PrintedDocument,
    page_sketch,
)
from tests.support.cells import (
    PAGE as PLAIN_PAGE,
    Drawing,
    draw_together,
    drawing,
    shades,
    stand,
)
from tests.support.samples import DESIGNS, size_id

ORANGE, PAPER, INK = "#f2a20d", "#fbf6ef", "#0b1a26"
# The room for the page in the smallest, the usual and a large window.
SIZES = [(38, 14), (38, 17), (52, 26)]
# The room for the papers of a new backup on Home in the usual and in a large window.
WINDOWS = [(56, 30), (96, 39)]
BACKUP = Document(kind="backup", page=PLAIN_PAGE, name="MAIN", pages=14)


def _draw(asked: Iterable[tuple[Document, tuple[int, int]]]) -> list[Drawing]:
    """Draw the first page of documents in one app, each in a room of its own size."""
    views = []
    for document, size in asked:
        view = PageView()
        view.document = document
        views.append((view, size))
    return draw_together(views)


@cache
def _drawn(
    document: Document, size: tuple[int, int] = (38, 17), *, planned: bool = False
) -> Drawing:
    view = PageView()
    view.document, view.planned = document, planned
    (picture,) = draw_together([(view, size)])
    return picture


def _words(picture: Drawing) -> str:
    return "\n".join(picture.letters)


def _page_box(picture: Drawing) -> tuple[int, int]:
    columns = {x for row in picture.halves for x, colour in enumerate(row) if colour == PAPER}
    rows = {y for y, row in enumerate(picture.halves) if PAPER in row}
    return max(columns) - min(columns) + 1, max(rows) - min(rows) + 1


def _sheets_behind(picture: Drawing) -> int:
    """Count them in the middle row, where each one looks out by a column on the right."""
    row = picture.halves[len(picture.halves) // 2]
    right_of_page = row[len(row) - row[::-1].index(PAPER) :]
    return sum(colour != picture.halves[0][0] for colour in right_of_page)


@pytest.mark.parametrize("paper_size", ["A4", "Letter", "A5"])
def test_the_page_has_the_proportions_of_its_paper(paper_size: str) -> None:
    real = page_sketch("sentinel", paper_size, PrintedDocument("backup"))
    page = replace(PLAIN_PAGE, width_mm=real.width_mm, height_mm=real.height_mm)
    pictures = _draw((replace(BACKUP, page=page), size) for size in SIZES)
    for size, picture in zip(SIZES, pictures, strict=True):
        width, height = _page_box(picture)
        # Half a line more or less is as close as cells can come.
        assert abs(height - width * real.height_mm / real.width_mm) <= 1.01, size


@pytest.mark.parametrize("size", [*SIZES, (12, 5), (3, 2), (1, 1)], ids=size_id)
def test_every_line_is_as_wide_as_the_picture(size: tuple[int, int]) -> None:
    picture = _drawn(BACKUP, size)
    assert [len(line) for line in picture.letters] == [size[0]] * size[1]


@pytest.mark.parametrize("size", SIZES, ids=size_id)
def test_the_page_says_its_number_and_how_many_there_are(size: tuple[int, int]) -> None:
    assert re.search(r"\b1 / 14\b", _words(_drawn(BACKUP, size)))
    assert re.search(r"\b1 / about 14\b", _words(_drawn(BACKUP, size, planned=True)))


def test_another_page_of_the_document_says_its_own_number() -> None:
    async def run() -> None:
        view = PageView()
        view.document = BACKUP
        async with stand(Container(view)) as opened:
            assert opened.desk.sees("PAGE 1 / 14")
            view.number = 14
            await opened.desk.until(lambda: opened.desk.sees("PAGE 14 / 14"), "the last page")
            view.document = None
            await opened.desk.until(lambda: not opened.desk.sees("PAGE"), "an empty place")

    asyncio.run(run())


@pytest.mark.parametrize("planned", [True, False])
def test_there_is_no_number_while_the_pages_are_not_counted(planned: bool) -> None:
    words = _words(_drawn(replace(BACKUP, pages=None), planned=planned))
    assert "MAIN DOCUMENT" in words
    assert not re.search(r"\d|PAGE|about", words)


def test_a_planned_number_is_never_shown_as_a_sure_one() -> None:
    """There is no room for "about" on a tiny page, so the number is not there either."""
    assert not re.search(r"\d", _words(_drawn(BACKUP, (12, 6), planned=True)))


def test_the_next_pages_lie_behind_it() -> None:
    pictures = _draw((replace(BACKUP, pages=pages), (38, 17)) for pages in (1, 2, 14, 54, None))
    assert list(map(_sheets_behind, pictures)) == [0, 1, 2, 5, 2]


def test_nothing_lies_behind_the_last_page_and_the_page_stays_where_it_is() -> None:
    views = [PageView() for _ in range(3)]
    for view, number in zip(views, (12, 13, 14), strict=True):
        view.document, view.number = BACKUP, number
    shown = draw_together([(view, (38, 17)) for view in views])
    assert [_sheets_behind(picture) for picture in shown] == [2, 1, 0]
    assert len({tuple(picture.halves[2]).index(PAPER) for picture in shown}) == 1
    assert len({_page_box(picture) for picture in shown}) == 1


def test_a_band_comes_only_from_the_page() -> None:
    """It is a plain field of colour. Its words could not be read, so there are none."""
    with_band = _drawn(replace(BACKUP, page=replace(PLAIN_PAGE, band=ORANGE), pages=1))
    assert ORANGE in with_band.halves[0]
    assert with_band.halves[0] == with_band.halves[1]
    assert not with_band.letters[0].strip()
    assert ORANGE not in _drawn(BACKUP).colours()


def test_the_rule_under_the_title_is_softer_than_it_is_printed() -> None:
    page = replace(PLAIN_PAGE, rule=ORANGE)
    with_rule, without = (
        _drawn(replace(BACKUP, page=each, pages=1)) for each in (page, PLAIN_PAGE)
    )
    (rule,) = with_rule.colours() - without.colours()
    assert rule != ORANGE
    # It goes across the whole page, in one half cell.
    assert [row.count(rule) for row in with_rule.halves if rule in row] == [_page_box(without)[0]]


def _greys(picture: Drawing) -> list[list[str]]:
    """The colours of each line below the title, from left to right, without the paper."""
    ground = picture.halves[0][0]
    return [
        greys
        for row in picture.halves[4:]
        if (greys := list(dict.fromkeys(c for c in row if c not in (ground, PAPER))))
    ]


def test_an_inventory_is_drawn_as_a_table() -> None:
    """Each row starts with a mark that is darker than the rest, and the text of a guide does not.

    Both are grey. Only what can be read has the ink of the page.
    """
    guide = _drawn(replace(BACKUP, kind="guide", pages=1))
    inventory = _drawn(replace(BACKUP, kind="inventory", pages=1))
    assert {len(greys) for greys in _greys(guide)} == {1}
    assert len(_greys(inventory)) >= 5
    for mark, line in _greys(inventory):
        assert Color.parse(mark).brightness < Color.parse(line).brightness
    assert INK not in guide.colours() | inventory.colours()


def test_the_guide_that_holds_the_passphrase_shows_it() -> None:
    async def run() -> None:
        view = PageView()
        view.document = guide = replace(BACKUP, kind="guide")
        async with stand(Container(view)) as opened:
            warning = opened.desk.app.get_css_variables()["warning"].lower()
            assert warning not in drawing(view).colours()
            view.document = replace(guide, holds_passphrase=True)
            picture = drawing(view)
            assert warning in picture.colours()
            assert "PASSPHRASE" in _words(picture)

    asyncio.run(run())


# The codes of a page


def _codes(picture: Drawing, page: PageSketch) -> list[Region]:
    """Find the codes: each starts with a corner, and goes on as long as the colours of codes do."""
    of_codes, halves = shades(page), picture.halves
    codes: list[Region] = []
    for y, row in enumerate(halves):
        for x, colour in enumerate(row):
            if colour != of_codes[-1] or any(code.contains(x, y) for code in codes):
                continue
            right = next((i for i in range(x, len(row)) if row[i] not in of_codes), len(row))
            end = next(
                (i for i in range(y, len(halves)) if halves[i][x] not in of_codes), len(halves)
            )
            codes.append(Region(x, y, right - x, end - y))
    return codes


def _sign(picture: Drawing, code: Region) -> list[list[str]]:
    return [row[code.x : code.right] for row in picture.halves[code.y : code.bottom]]


def _have_three_corners(sign: Sequence[Sequence[str]], page: PageSketch) -> bool:
    """The fourth one is as light as the rest, as on a real code. A loose dot can be there."""
    corner = shades(page)[-1]
    corners = [sign[0][0], sign[0][-1], sign[-1][0], sign[-1][-1]]
    are_dark = [colour == corner for colour in corners]
    return len(sign) == len(sign[0]) and are_dark == [True, True, True, False]


def _are_apart(codes: Sequence[Region]) -> bool:
    """Tell whether paper is all around each code."""
    return not any(one.grow((1, 1, 1, 1)).overlaps(other) for one, other in combinations(codes, 2))


def _draw_on_home(asked: Iterable[tuple[Sequence[Paper], tuple[int, int]]]) -> list[Drawing]:
    """Draw the papers of Home in one app, each time in a room of its own size."""
    views = []
    for papers, size in asked:
        fan = PageFan()
        fan.fan = Fan("backup", tuple(papers))
        views.append((fan, size))
    return draw_together(views)


def test_codes_on_a_small_page_do_not_run_into_one_block() -> None:
    page, sizes = page_sketch("sentinel", "A5", PrintedDocument("backup")), (*WINDOWS, (52, 28))
    pictures = _draw_on_home(([Paper(page, "MAIN")], size) for size in sizes)
    for size, picture in zip(sizes, pictures, strict=True):
        codes = _codes(picture, page)
        # One large code stands above two small ones.
        large, *small = codes
        assert len(small) == 2 == len(page.codes) - 1, size
        assert all(code.width < large.width and code.y > large.bottom for code in small), size
        assert _are_apart(codes), size


@pytest.mark.parametrize("design", DESIGNS)
def test_every_code_is_a_light_tile_with_three_darker_corners(design: str) -> None:
    cases = list(product(("A4", "Letter"), WINDOWS))
    pages = {paper: page_sketch(design, paper, PrintedDocument("backup")) for paper, _ in cases}
    asked = []
    for paper, size in cases:
        guide = Paper(page_sketch(design, paper, PrintedDocument("guide")), "RECOVERY")
        asked.append(([Paper(pages[paper], "MAIN"), *[guide] * 3], size))
    for case, picture in zip(cases, _draw_on_home(asked), strict=True):
        page = pages[case[0]]
        codes = _codes(picture, page)
        assert len(codes) == len(page.codes), case
        assert _are_apart(codes), case
        assert all(_have_three_corners(_sign(picture, code), page) for code in codes), case


@pytest.mark.parametrize(
    ("design", "paper", "size", "count"),
    [("ledger", "A4", (23, 16), 12), ("forge", "A5", (16, 11), 4)],
    ids=["ledger-A4-23x16", "forge-A5-16x11"],
)
def test_a_tiny_code_still_has_its_three_corners(
    design: str, paper: str, size: tuple[int, int], count: int
) -> None:
    page = page_sketch(design, paper, PrintedDocument("backup"))
    picture = _drawn(replace(BACKUP, page=page, pages=1), size)
    codes = _codes(picture, page)
    assert len(codes) == count
    assert max(code.width for code in codes) <= 5
    assert _are_apart(codes)
    assert all(_have_three_corners(_sign(picture, code), page) for code in codes)


def test_no_corner_is_as_wide_as_the_one_of_a_real_code() -> None:
    """The corners of a real code are 7 dots wide. A camera would look for one here."""
    sizes = ((16, 12), (38, 17), (60, 43), (110, 80))
    cases = [
        (
            replace(
                PLAIN_PAGE, codes=(CodeSlot(x=0.2, y=0.4, width=part, height=part * 210 / 297),)
            ),
            size,
        )
        for part, size in product((0.1, 0.2, 0.3, 0.44), sizes)
    ]
    pictures = _draw((replace(BACKUP, page=page, pages=1), size) for page, size in cases)
    for (page, size), picture in zip(cases, pictures, strict=True):
        (code,) = _codes(picture, page)
        sign, corner = _sign(picture, code), shades(page)[-1]
        assert _have_three_corners(sign, page), (page.codes, size)
        for line in (*sign, *zip(*sign, strict=True)):
            runs = "".join("#" if colour == corner else " " for colour in line).split()
            assert max(map(len, runs), default=0) < 7, (page.codes, size)


def test_a_code_always_looks_the_same_and_the_next_one_looks_different() -> None:
    page = replace(
        PLAIN_PAGE, codes=tuple(CodeSlot(x=x, y=0.4, width=0.35, height=0.25) for x in (0.1, 0.55))
    )

    def signs(document: Document) -> list[list[list[str]]]:
        picture = _drawn(document, (60, 43))
        return [_sign(picture, code) for code in _codes(picture, page)]

    first, second = signs(replace(BACKUP, page=page, pages=1))
    assert any(shades(page)[1] in row for row in first)
    assert signs(replace(BACKUP, page=page, pages=1, name="ANOTHER")) == [first, second]
    assert len(first) == len(second)
    assert first != second


def test_codes_that_have_no_room_are_left_out_and_the_others_stay_apart() -> None:
    slots = tuple(
        CodeSlot(x=x, y=y / 10, width=0.2, height=0.14)
        for y in range(2, 9)
        for x in (0.1, 0.4, 0.7)
    )
    page = replace(PLAIN_PAGE, codes=slots)
    codes = _codes(_drawn(replace(BACKUP, page=page, pages=1), (9, 6)), page)
    assert 0 < len(codes) < len(slots)
    assert _are_apart(codes)
