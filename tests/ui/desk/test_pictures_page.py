"""The page on New backup with the next ones behind it, read from the lines it draws."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace

import pytest
from textual.containers import Container

from ethernity.app.desk.pictures import Document, Fan, PageFan, PageView, Paper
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
    with_band = replace(PLAIN_PAGE, band=Band(ORANGE, ("DO NOT UPLOAD",), "#101010"))
    picture = _drawn(replace(BACKUP, page=with_band))
    assert "DO NOT UPLOAD" in picture.letters[0]
    assert ORANGE in picture.colours()
    assert ORANGE not in _drawn(BACKUP).colours()


def test_an_inventory_is_drawn_as_a_table() -> None:
    """Each row starts with a mark in the ink of the page, and the text of a guide does not."""
    guide = _drawn(replace(BACKUP, kind="guide"))
    inventory = _drawn(replace(BACKUP, kind="inventory"))
    assert sum(INK in row for row in guide.halves) == 0
    assert sum(INK in row for row in inventory.halves) >= 5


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


def _groups(lines: list[list[str]], ink: str, *, gap: int) -> list[list[list[str]]]:
    """Lines with ink that belong together. ``gap`` empty lines or more are between two."""
    groups: list[list[list[str]]] = []
    last = -gap - 1
    for index, line in enumerate(lines):
        if ink in line:
            if index - last > gap:
                groups.append([])
            groups[-1].append(line)
            last = index
    return groups


@pytest.mark.parametrize("size", [(56, 30), (52, 28), (96, 39)])
def test_codes_on_a_small_page_do_not_run_into_one_block(size: tuple[int, int]) -> None:
    """Dots inside a code are one apart, so codes need more than that between them."""
    page = replace(page_sketch("sentinel", "A5", PrintedDocument("backup")), rule=None)
    assert page.ink is not None

    async def run() -> Drawing:
        papers = PageFan()
        papers.fan = Fan("backup", (Paper(page, "MAIN"),))
        papers.styles.width, papers.styles.height = size
        async with stand(Container(papers), size=(max(size[0], 116), max(size[1] + 1, 34))):
            return drawing(papers)

    # One large code stands above two small ones.
    large, small = _groups(asyncio.run(run()).halves, page.ink, gap=2)
    columns = [list(column) for column in zip(*small, strict=True)]
    assert len(large) > len(small)
    assert len(_groups(columns, page.ink, gap=2)) == 2


# The papers of a new backup on Home in the usual and in a large window: the start of each code in
# its first line. The corners have 2 dots, or 3 from 7 dots on, and a free one beside them.
@pytest.mark.parametrize(
    ("design", "paper", "size", "code"),
    [
        ("sentinel", "A4", (56, 30), "### ###"),
        ("sentinel", "Letter", (56, 30), "### ###"),
        ("forge", "A4", (56, 30), "### ###"),
        ("forge", "Letter", (56, 30), "### ###"),
        ("archive", "A4", (56, 30), "##  ##"),
        ("archive", "Letter", (56, 30), "## ##"),
        ("ledger", "A4", (56, 30), "##  ##"),
        ("ledger", "Letter", (56, 30), "## ##"),
        ("maritime", "A4", (56, 30), "##  ##"),
        ("maritime", "Letter", (56, 30), "## ##"),
        ("sentinel", "A4", (96, 39), "### [# ]{2} ###"),
        ("sentinel", "Letter", (96, 39), "### [# ]{2} ###"),
        ("forge", "A4", (96, 39), "### [# ]{2} ###"),
        ("forge", "Letter", (96, 39), "### [# ]{2} ###"),
        ("archive", "A4", (96, 39), "### [# ]{2} ###"),
        ("archive", "Letter", (96, 39), "###  ###"),
        ("ledger", "A4", (96, 39), "### [# ] ###"),
        ("ledger", "Letter", (96, 39), "###  ###"),
        ("maritime", "A4", (96, 39), "### [# ] ###"),
        ("maritime", "Letter", (96, 39), "###  ###"),
    ],
)
def test_small_codes_with_room_between_them_have_three_corners(
    design: str, paper: str, size: tuple[int, int], code: str
) -> None:
    backup = Paper(page_sketch(design, paper, PrintedDocument("backup")), "MAIN")
    others = [Paper(page_sketch(design, paper, PrintedDocument("guide")), "RECOVERY")] * 3
    assert backup.page.ink is not None

    async def run() -> Drawing:
        papers = PageFan()
        papers.fan = Fan("backup", (backup, *others))
        papers.styles.width, papers.styles.height = size
        async with stand(Container(papers), size=(max(size[0], 116), max(size[1] + 1, 34))):
            return drawing(papers)

    ink = backup.page.ink
    rows = ["".join("#" if c == ink else " " for c in row) for row in asyncio.run(run()).halves]
    # Three codes stand side by side, with one to four free dots between two of them.
    three = re.compile(" {1,4}".join([code] * 3))
    assert sum(three.search(row) is not None for row in rows) >= len(backup.page.codes) // 3


@pytest.mark.parametrize(
    ("design", "paper", "size", "lines", "in_a_line"),
    [("ledger", "A4", (23, 16), 4, 3), ("forge", "A5", (16, 11), 2, 2)],
)
def test_a_code_too_small_for_corners_or_too_close_to_the_next_is_one_ring(
    design: str, paper: str, size: tuple[int, int], lines: int, in_a_line: int
) -> None:
    """It has white in it and ink all around."""
    page = replace(page_sketch(design, paper, PrintedDocument("backup")), rule=None)
    assert page.ink is not None
    halves = _drawn(replace(BACKUP, page=page, pages=1), size).halves
    rows = _groups(halves, page.ink, gap=1)[-lines:]
    assert len(rows) == lines
    for row in rows:
        codes = _groups([list(column) for column in zip(*row, strict=True)], page.ink, gap=1)
        assert len(codes) == in_a_line
        for code in codes:
            assert {colour for side in (code[0], code[-1]) for colour in side} == {page.ink}
            assert len({colour for line in code for colour in line}) == 2


def test_codes_that_have_no_room_are_left_out_and_the_others_stay_apart() -> None:
    codes = tuple(CodeSlot(x, y / 10, 0.2, 0.14) for y in range(2, 9) for x in (0.1, 0.4, 0.7))
    page = replace(PLAIN_PAGE, codes=codes)
    halves = _drawn(replace(BACKUP, page=page, pages=1), (9, 6)).halves
    inked = {
        (x, y) for y, row in enumerate(halves) for x, colour in enumerate(row) if colour == INK
    }
    assert inked
    assert not any((x, y + 1) in inked or (x + 1, y) in inked for x, y in inked)
