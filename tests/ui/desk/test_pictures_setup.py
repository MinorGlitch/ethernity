"""The papers of the first setup, read from the lines they draw."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from itertools import product

import pytest
from textual.containers import Container

from ethernity.app.desk.pictures.fan import (
    BlankPapers,
    Fan,
    PageFan,
    Paper,
    SetupPapers,
    SetupPicture,
    SheetRow,
)
from ethernity.app.desk.printing.page_sketch import CodeSlot
from ethernity.app.desk.task_story import task_story
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SUGGESTED_RECOVERY
from ethernity.page_sizes import PAPER_SIZES
from tests.support.cells import SAMPLE_PAGE, Drawing, draw_together, drawing, stand
from tests.support.samples import DESIGNS, PAPER_NAMES, size_id

BAND = "#f2a20d"
CODES = tuple(CodeSlot(x=x, y=0.6, width=0.21, height=0.15) for x in (0.1, 0.4, 0.7))
MAIN_PAGE = replace(SAMPLE_PAGE, band=BAND, codes=CODES)
SHEET_PAGE = replace(
    SAMPLE_PAGE,
    title="SHARD DOCUMENT",
    band=BAND,
    codes=(CodeSlot(x=0.34, y=0.28, width=0.32, height=0.23),),
)
MAIN, SHEET = Paper(MAIN_PAGE, "MAIN"), Paper(SHEET_PAGE, "SHARD 1")
GUIDE = Paper(replace(SAMPLE_PAGE, title="RECOVERY DOCUMENT", band=BAND), "RECOVERY")
BACKUP = Fan("backup", (MAIN, GUIDE, SHEET, replace(SHEET, name="SHARD 2")))
A4 = BlankPapers(name="A4", width="210 mm", height="297 mm", width_mm=210, height_mm=297)
A5 = BlankPapers(name="A5", width="148 mm", height="210 mm", width_mm=148, height_mm=210)

# The room for the papers in the smallest, the usual and a large window.
SIZES = [(52, 28), (56, 30), (96, 39)]
# The room in a window of 160 x 48, where the picture is as high as it can be for its papers.
HIGH = (87, 43)
# The rooms in windows of 130 x 43 and 170 x 36, which have other proportions.
BETWEEN = [(66, 37), (93, 30)]
# The rooms in windows of 160 x 45, 160 x 48, 200 x 54 and 240 x 65.
LARGE = [(87, 40), HIGH, (95, 49), (115, 60)]


def _drawn(papers: PageFan, *pictures: SetupPicture, size: tuple[int, int] = (56, 30)) -> Drawing:
    """Draw the papers. Several pictures follow each other as on the screen."""

    async def run() -> Drawing:
        width, height = size
        async with stand(Container(papers), size=(max(width, 116), max(height + 1, 34))) as opened:
            papers.styles.width, papers.styles.height = width, height
            await opened.pilot.pause()
            for picture in pictures:
                if isinstance(papers, SetupPapers):
                    papers.picture = picture
                await opened.pilot.pause()
                await opened.pilot.wait_for_animation()
            assert papers.size == size
            return drawing(papers)

    return asyncio.run(run())


def _drawn_together(asked: Iterable[tuple[SetupPicture, tuple[int, int]]]) -> list[Drawing]:
    """Draw several pictures in one app, each in a room of its own size."""
    views = []
    for picture, size in asked:
        papers = SetupPapers()
        papers.picture = picture
        views.append((papers, size))
    return draw_together(views)


def _words(picture: Drawing) -> str:
    return "\n".join(picture.letters)


def _ground(picture: Drawing) -> str:
    return picture.halves[0][0]


def _paper_rows(picture: Drawing) -> list[int]:
    """The rows that a paper is on, by the brightest colour of all."""
    brightest = max(picture.colours(), key=lambda colour: int(colour[1:3], 16))
    return [y for y, row in enumerate(picture.halves) if brightest in row]


def _last_drawn(rows: list[list[str]], ground: str) -> int:
    """The last row that has more on it than the ground."""
    return max(y for y, row in enumerate(rows) if set(row) != {ground})


def _sheets(count: int, needed: int, paper: str = "A4") -> SheetRow:
    size = PAPER_SIZES[paper]
    main, sheet = (
        replace(page, width_mm=size.width_mm, height_mm=size.height_mm)
        for page in (MAIN_PAGE, SHEET_PAGE)
    )
    sheets = tuple(Paper(sheet, f"SHARD {number}") for number in range(1, count + 1))
    return SheetRow(Paper(main, "MAIN"), sheets, needed)


@pytest.mark.parametrize("size", SIZES, ids=size_id)
def test_the_printed_papers_are_those_of_home(size: tuple[int, int]) -> None:
    """So nothing on them moves when the setup ends."""

    home = PageFan()
    home.fan = BACKUP
    assert _drawn(SetupPapers(), BACKUP, size=size) == _drawn(home, size=size)


@pytest.mark.parametrize("size", SIZES, ids=size_id)
@pytest.mark.parametrize("blank", [A4, A5], ids=["A4", "A5"])
def test_blank_paper_says_its_name_and_size(blank: BlankPapers, size: tuple[int, int]) -> None:
    words = _words(_drawn(SetupPapers(), blank, size=size))
    assert all(words.count(each) == 1 for each in (blank.name, blank.width, blank.height))


def test_a_small_paper_is_drawn_small_around_the_middle_of_the_others() -> None:
    large, small = (_paper_rows(_drawn(SetupPapers(), blank)) for blank in (A4, A5))
    assert len(small) < len(large)
    assert small[0] > large[0]
    assert small[-1] < large[-1]
    assert abs((small[0] + small[-1]) - (large[0] + large[-1])) <= 4


def test_the_name_of_every_sheet_can_be_read() -> None:
    cases = list(product((1, 2, 3, 5, 7), SIZES))
    pictures = _drawn_together((_sheets(count, 1), size) for count, size in cases)
    for (count, size), picture in zip(cases, pictures, strict=True):
        names = [_words(picture).count(f"SHARD {number}") for number in range(1, count + 1)]
        assert names == [1] * count, (count, size)


# What the setup offers, on each paper that it offers.
_COUNTS = [quorum.total for quorum in SUGGESTED_RECOVERY]
_OFFERED = pytest.mark.parametrize("count", _COUNTS)
_ON_EACH_PAPER = pytest.mark.parametrize("paper", PAPER_NAMES)


@_ON_EACH_PAPER
def test_the_name_of_every_sheet_can_be_read_on_every_paper(paper: str) -> None:
    cases = list(product(_COUNTS, (*SIZES, *BETWEEN)))
    pictures = _drawn_together((_sheets(count, 1, paper), size) for count, size in cases)
    for (count, size), picture in zip(cases, pictures, strict=True):
        words = _words(picture)
        assert [n for n in range(1, count + 1) if f"SHARD {n}" not in words] == [], (count, size)


@_ON_EACH_PAPER
def test_the_head_of_every_sheet_can_be_read_in_a_large_window(paper: str) -> None:
    """A sheet that is wide enough has its whole title, which is the same on all of them."""
    cases = list(product(_COUNTS, LARGE))
    pictures = _drawn_together((_sheets(count, 1, paper), size) for count, size in cases)
    for (count, size), picture in zip(cases, pictures, strict=True):
        words = _words(picture)
        names = [words.count(f"SHARD {number}") for number in range(1, count + 1)]
        titles = words.count("SHARD DOCUMENT")
        assert (names, titles) in (([1] * count, 0), ([0] * count, count)), (count, size)


@_OFFERED
@_ON_EACH_PAPER
def test_the_rule_under_the_name_of_every_sheet_is_seen(paper: str, count: int) -> None:
    row = _sheets(count, count, paper)
    rules = ("#ff0000", "#00ff00", "#0000ff", "#ffff00", "#ff00ff")[:count]
    # Each sheet has a rule of its own colour, and then none has one.
    ruled, bare = (
        replace(
            row,
            sheets=tuple(
                replace(sheet, page=replace(sheet.page, rule=rule))
                for sheet, rule in zip(row.sheets, colours, strict=True)
            ),
        )
        for colours in (rules, [None] * count)
    )
    sizes, hidden = (*SIZES, *BETWEEN, *LARGE), {}
    pictures = _drawn_together([(each, size) for size in sizes for each in (ruled, bare)])
    for size, picture, without in zip(sizes, pictures[::2], pictures[1::2], strict=True):
        usual = without.colours()
        seen = Counter(colour for line in picture.halves for colour in line if colour not in usual)
        # Nothing lies on the last sheet, and all are of one size.
        if len(seen) != count or len(set(seen.values())) > 1:
            hidden[size] = sorted(seen.values())
    assert not hidden


@_ON_EACH_PAPER
def test_the_sheets_are_whole_and_end_with_the_page_beside_them(paper: str) -> None:
    cases = list(product(_COUNTS, (*SIZES, HIGH)))
    pictures = _drawn_together((_sheets(count, count, paper), size) for count, size in cases)
    for (count, size), picture in zip(cases, pictures, strict=True):
        ground, middle = _ground(picture), size[0] * 3 // 5
        # Not even a shadow reaches an edge.
        rows, columns = picture.halves, list(zip(*picture.halves, strict=True))
        assert {*rows[0], *rows[-1], *columns[0], *columns[-1]} == {ground}, (count, size)
        page = _last_drawn([row[:middle] for row in picture.halves], ground)
        sheets = _last_drawn([row[-size[0] // 3 :] for row in picture.halves], ground)
        assert sheets == page, (count, size)


def test_every_printed_paper_says_its_name_in_the_smallest_window() -> None:
    papers = task_story("backup", RECOMMENDED_RECOVERY).papers
    cases = list(product(PAPER_NAMES, DESIGNS))
    fans = [
        Fan("backup", tuple(Paper(p.first_page(design, paper), p.name) for p in papers))
        for paper, design in cases
    ]
    for case, picture in zip(cases, _drawn_together((fan, SIZES[0]) for fan in fans), strict=True):
        words = _words(picture)
        assert [name for name in ("MAIN", "RECOVERY", "SHARD 1") if name not in words] == [], case


def test_the_sheets_that_may_get_lost_are_dim() -> None:
    all_lit, some_lit = (_drawn(SetupPapers(), _sheets(5, needed)) for needed in (5, 3))
    assert all_lit.letters == some_lit.letters
    changed = {
        x
        for lit, dim in zip(all_lit.halves, some_lit.halves, strict=True)
        for x, (before, after) in enumerate(zip(lit, dim, strict=True))
        if before != after
    }
    # Only the sheets change, not the backup on the left of them.
    assert changed
    assert min(changed) > len(all_lit.halves[0]) // 2


def test_the_backup_stays_where_it_is_from_one_question_to_the_next() -> None:
    printed, dealt = (_drawn(SetupPapers(), each) for each in (BACKUP, _sheets(3, 2)))
    # What lies behind it changes, so this looks at its left part.
    part = len(printed.halves[0]) * 2 // 5
    assert [row[:part] for row in printed.halves] == [row[:part] for row in dealt.halves]


def test_in_the_end_nothing_is_left_of_the_picture_before() -> None:
    row = _sheets(5, 3)
    assert _drawn(SetupPapers(), A4, BACKUP, A5, BACKUP, row) == _drawn(SetupPapers(), row)


def test_there_is_nothing_to_see_before_the_first_picture() -> None:
    empty = _drawn(SetupPapers())
    assert empty.colours() == {_ground(empty)}
