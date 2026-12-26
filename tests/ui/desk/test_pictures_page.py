"""The page on New backup with the next ones behind it, read from the lines it draws."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import replace
from itertools import combinations

import pytest
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region

from ethernity.app.desk.pictures import Document, Fan, PageFan, PageView, Paper, PrintedPage
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from tests.support.desk import Band, CodeSlot, Drawing, SamplePage, drawing
from tests.support.desk_sampler import stand

ORANGE, PAPER, INK = "#f2a20d", "#fbf6ef", "#0b1a26"
# The room for the page in the smallest, the usual and a large window.
SIZES = [(38, 14), (38, 17), (52, 26)]
PLAIN_PAGE = SamplePage(paper=PAPER, ink=INK, rule=None)
BACKUP = Document(kind="backup", page=PLAIN_PAGE, name="MAIN", pages=14)


def _drawn(
    document: Document | None, size: tuple[int, int] = (38, 17), *, planned: bool = False
) -> Drawing:
    async def run() -> Drawing:
        view = PageView()
        view.document, view.planned = document, planned
        view.styles.width, view.styles.height = size
        async with stand(Container(view)):
            assert view.size == size
            return drawing(view)

    return asyncio.run(run())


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


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("paper_size", ["A4", "Letter", "A5"])
def test_the_page_has_the_proportions_of_its_paper(paper_size: str, size: tuple[int, int]) -> None:
    real = page_sketch("sentinel", paper_size, PrintedDocument("backup"))
    page = replace(PLAIN_PAGE, width_mm=real.width_mm, height_mm=real.height_mm)
    width, height = _page_box(_drawn(replace(BACKUP, page=page), size))
    # Half a line more or less is as close as cells can come.
    assert abs(height - width * real.height_mm / real.width_mm) <= 1.01


@pytest.mark.parametrize("size", [*SIZES, (12, 5), (3, 2), (1, 1)])
def test_every_line_is_as_wide_as_the_picture(size: tuple[int, int]) -> None:
    picture = _drawn(BACKUP, size)
    assert [len(line) for line in picture.letters] == [size[0]] * size[1]


@pytest.mark.parametrize("size", SIZES)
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
    behind = [
        _sheets_behind(_drawn(replace(BACKUP, pages=pages))) for pages in (1, 2, 14, 54, None)
    ]
    assert behind == [0, 1, 2, 5, 2]


def test_nothing_lies_behind_the_last_page_and_the_page_stays_where_it_is() -> None:
    async def run(number: int) -> Drawing:
        view = PageView()
        view.document, view.number = BACKUP, number
        view.styles.width, view.styles.height = 38, 17
        async with stand(Container(view)):
            return drawing(view)

    shown = [asyncio.run(run(number)) for number in (12, 13, 14)]
    assert [_sheets_behind(picture) for picture in shown] == [2, 1, 0]
    assert len({tuple(picture.halves[2]).index(PAPER) for picture in shown}) == 1
    assert len({_page_box(picture) for picture in shown}) == 1


def test_a_band_comes_only_from_the_page() -> None:
    """It is a plain field of colour. Its words could not be read, so there are none."""
    with_band = _drawn(replace(BACKUP, page=replace(PLAIN_PAGE, band=Band(ORANGE)), pages=1))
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

# How much of the ink of the page a code has: its light tile, its loose dots and its corners. On a
# page with more than a few codes the dots are fainter.
TILE, DOT, CALM_DOT, CORNER = 0.1, 0.36, 0.22, 0.62
FEW_CODES = 4


def _shades(page: PrintedPage) -> tuple[str, str, str]:
    """The colours of the tile, the loose dots and the corners of the codes on a page."""
    assert page.paper is not None and page.ink is not None
    paper, ink = Color.parse(page.paper), Color.parse(page.ink)
    of_dots = DOT if len(page.codes) <= FEW_CODES else CALM_DOT
    tile, dot, corner = (paper.blend(ink, part).hex.lower() for part in (TILE, of_dots, CORNER))
    return tile, dot, corner


def _codes(picture: Drawing, page: PrintedPage) -> list[Region]:
    """Find the codes: each starts with a corner, and goes on as long as the colours of codes do."""
    shades, halves = _shades(page), picture.halves
    codes: list[Region] = []
    for y, row in enumerate(halves):
        for x, colour in enumerate(row):
            if colour != shades[-1] or any(code.contains(x, y) for code in codes):
                continue
            right = next((i for i in range(x, len(row)) if row[i] not in shades), len(row))
            end = next(
                (i for i in range(y, len(halves)) if halves[i][x] not in shades), len(halves)
            )
            codes.append(Region(x, y, right - x, end - y))
    return codes


def _sign(picture: Drawing, code: Region) -> list[list[str]]:
    return [row[code.x : code.right] for row in picture.halves[code.y : code.bottom]]


def _have_three_corners(sign: Sequence[Sequence[str]], page: PrintedPage) -> bool:
    """The fourth one is as light as the rest, as on a real code. A loose dot can be there."""
    corner = _shades(page)[-1]
    corners = [sign[0][0], sign[0][-1], sign[-1][0], sign[-1][-1]]
    are_dark = [colour == corner for colour in corners]
    return len(sign) == len(sign[0]) and are_dark == [True, True, True, False]


def _are_apart(codes: Sequence[Region]) -> bool:
    """Tell whether paper is all around each code."""
    return not any(one.grow((1, 1, 1, 1)).overlaps(other) for one, other in combinations(codes, 2))


def _drawn_on_home(papers: Sequence[Paper], size: tuple[int, int]) -> Drawing:
    async def run() -> Drawing:
        fan = PageFan()
        fan.fan = Fan("backup", tuple(papers))
        fan.styles.width, fan.styles.height = size
        async with stand(Container(fan), size=(max(size[0], 116), max(size[1] + 1, 34))):
            return drawing(fan)

    return asyncio.run(run())


@pytest.mark.parametrize("size", [(56, 30), (52, 28), (96, 39)])
def test_codes_on_a_small_page_do_not_run_into_one_block(size: tuple[int, int]) -> None:
    page = page_sketch("sentinel", "A5", PrintedDocument("backup"))
    codes = _codes(_drawn_on_home([Paper(page, "MAIN")], size), page)
    # One large code stands above two small ones.
    large, *small = codes
    assert len(small) == 2 == len(page.codes) - 1
    assert all(code.width < large.width and code.y > large.bottom for code in small)
    assert _are_apart(codes)


# The papers of a new backup on Home in the usual and in a large window.
@pytest.mark.parametrize("size", [(56, 30), (96, 39)])
@pytest.mark.parametrize("paper", ["A4", "Letter"])
@pytest.mark.parametrize("design", ["sentinel", "archive", "forge", "ledger", "maritime"])
def test_every_code_is_a_light_tile_with_three_darker_corners(
    design: str, paper: str, size: tuple[int, int]
) -> None:
    page = page_sketch(design, paper, PrintedDocument("backup"))
    guide = Paper(page_sketch(design, paper, PrintedDocument("guide")), "RECOVERY")
    picture = _drawn_on_home([Paper(page, "MAIN"), *[guide] * 3], size)
    codes = _codes(picture, page)
    assert len(codes) == len(page.codes)
    assert _are_apart(codes)
    assert all(_have_three_corners(_sign(picture, code), page) for code in codes)


@pytest.mark.parametrize(
    ("design", "paper", "size", "count"),
    [("ledger", "A4", (23, 16), 12), ("forge", "A5", (16, 11), 4)],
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


@pytest.mark.parametrize("part", [0.1, 0.2, 0.3, 0.44])
@pytest.mark.parametrize("size", [(16, 12), (38, 17), (60, 43), (110, 80)])
def test_no_corner_is_as_wide_as_the_one_of_a_real_code(part: float, size: tuple[int, int]) -> None:
    """The corners of a real code are 7 dots wide. A camera would look for one here."""
    page = replace(PLAIN_PAGE, codes=(CodeSlot(0.2, 0.4, part, part * 210 / 297),))
    picture = _drawn(replace(BACKUP, page=page, pages=1), size)
    (code,) = _codes(picture, page)
    sign, corner = _sign(picture, code), _shades(page)[-1]
    assert _have_three_corners(sign, page)
    for line in (*sign, *zip(*sign, strict=True)):
        runs = "".join("#" if colour == corner else " " for colour in line).split()
        assert max(map(len, runs), default=0) < 7


def test_a_code_always_looks_the_same_and_the_next_one_looks_different() -> None:
    page = replace(PLAIN_PAGE, codes=tuple(CodeSlot(x, 0.4, 0.35, 0.25) for x in (0.1, 0.55)))

    def signs(document: Document) -> list[list[list[str]]]:
        picture = _drawn(document, (60, 43))
        return [_sign(picture, code) for code in _codes(picture, page)]

    first, second = signs(replace(BACKUP, page=page, pages=1))
    assert any(_shades(page)[1] in row for row in first)
    assert signs(replace(BACKUP, page=page, pages=1, name="ANOTHER")) == [first, second]
    assert len(first) == len(second)
    assert first != second


def test_codes_that_have_no_room_are_left_out_and_the_others_stay_apart() -> None:
    slots = tuple(CodeSlot(x, y / 10, 0.2, 0.14) for y in range(2, 9) for x in (0.1, 0.4, 0.7))
    page = replace(PLAIN_PAGE, codes=slots)
    codes = _codes(_drawn(replace(BACKUP, page=page, pages=1), (9, 6)), page)
    assert 0 < len(codes) < len(slots)
    assert _are_apart(codes)
