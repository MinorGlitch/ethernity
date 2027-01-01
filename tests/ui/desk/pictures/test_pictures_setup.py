"""The papers of the first setup, read from the lines they draw."""

from __future__ import annotations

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

    home, setup = PageFan(), SetupPapers()
    home.fan = setup.picture = BACKUP
    before, after = draw_together([(setup, size), (home, size)])
    assert before == after


@pytest.mark.parametrize("size", SIZES, ids=size_id)
def test_blank_paper_shows_its_size_and_stays_centered(size: tuple[int, int]) -> None:
    pictures = _drawn_together([(A4, size), (A5, size)])
    for blank, picture in zip((A4, A5), pictures, strict=True):
        words = _words(picture)
        assert all(words.count(each) == 1 for each in (blank.name, blank.width, blank.height))
    large, small = map(_paper_rows, pictures)
    assert len(small) < len(large)
    assert small[0] > large[0]
    assert small[-1] < large[-1]
    assert abs((small[0] + small[-1]) - (large[0] + large[-1])) <= 4


# What the setup offers, on each paper that it offers.
_COUNTS = [quorum.total for quorum in SUGGESTED_RECOVERY]


@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_each_sheet_has_its_number_or_full_heading(paper: str) -> None:
    cases = list(product(_COUNTS, (*SIZES, *BETWEEN, *LARGE)))
    if paper == "A4":
        cases.extend((count, SIZES[0]) for count in (1, 2, 7))
    pictures = _drawn_together((_sheets(count, 1, paper), size) for count, size in cases)
    for (count, size), picture in zip(cases, pictures, strict=True):
        words = _words(picture)
        titles = words.count("SHARD DOCUMENT")
        assert titles == 0 or (size in LARGE and titles == count), (count, size)
        assert [words.count(f"SHARD {n}") for n in range(1, count + 1)] == [
            int(not titles)
        ] * count, (count, size)


@pytest.mark.parametrize("count", _COUNTS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_sheets_show_all_rules_and_end_level_with_the_backup(paper: str, count: int) -> None:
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
    sizes = [SIZES[0], SIZES[1], BETWEEN[0], HIGH, LARGE[-1]]
    pictures = _drawn_together((each, size) for size in sizes for each in (ruled, bare))
    for size, picture, without in zip(sizes, pictures[::2], pictures[1::2], strict=True):
        usual = without.colours()
        seen = Counter(colour for line in picture.halves for colour in line if colour not in usual)
        assert len(seen) == count and len(set(seen.values())) == 1, (size, seen)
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
    all_lit, some_lit = _drawn_together((_sheets(5, needed), SIZES[1]) for needed in (5, 3))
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
    printed, dealt = _drawn_together((each, SIZES[1]) for each in (BACKUP, _sheets(3, 2)))
    # What lies behind it changes, so this looks at its left part.
    part = len(printed.halves[0]) * 2 // 5
    assert [row[:part] for row in printed.halves] == [row[:part] for row in dealt.halves]


async def test_setup_starts_empty_and_finishes_on_the_last_picture() -> None:
    changing, final = SetupPapers(), SetupPapers()
    final.picture = row = _sheets(5, 3)
    for papers in (changing, final):
        papers.styles.width, papers.styles.height = SIZES[1]
        papers.styles.position = "absolute"
    async with stand(Container(changing, final)) as opened:
        empty = drawing(changing)
        assert empty.colours() == {_ground(empty)}
        for picture in (A4, BACKUP, A5, BACKUP, row):
            changing.picture = picture
            await opened.pilot.pause()
            await opened.pilot.wait_for_animation()
        assert drawing(changing) == drawing(final)


def test_setup_reserves_fine_detail_for_wide_sheets() -> None:
    # The sheets are half as wide as the main document. At these two
    # window sizes they occupy 39 and 40 columns respectively.
    page = task_story("backup", RECOMMENDED_RECOVERY).papers[2].first_page("sentinel", "A4")
    row = _sheets(3, 2)
    printed = replace(row, sheets=(Paper(page, "SHARD 1"), *row.sheets[1:]))
    plain = replace(row, sheets=(Paper(replace(page, marks=()), "SHARD 1"), *row.sheets[1:]))
    narrow, simple, wide, bare = _drawn_together(
        (picture, size) for size in ((135, 83), (138, 85)) for picture in (printed, plain)
    )
    assert narrow == simple
    assert wide != bare
