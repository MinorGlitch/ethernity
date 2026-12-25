"""The papers of the first setup, read from the lines they draw."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from textual.containers import Container

from ethernity.app.desk.pictures import (
    BlankPapers,
    Fan,
    PageFan,
    Paper,
    SetupPapers,
    SetupPicture,
    SheetRow,
)
from tests.support.desk import Band, CodeSlot, Drawing, SamplePage, drawing
from tests.support.desk_sampler import stand

BAND = Band("#f2a20d", ("OFFLINE HANDLING ONLY",), "#101010")
CODES = tuple(CodeSlot(x, 0.6, 0.21, 0.15) for x in (0.1, 0.4, 0.7))
MAIN = Paper(SamplePage(subtitle="PASSPHRASE-PROTECTED", band=BAND, codes=CODES), "MAIN")
SHEET = Paper(
    SamplePage("SHARD DOCUMENT", band=BAND, codes=(CodeSlot(0.34, 0.28, 0.32, 0.23),)), "SHARD 1"
)
GUIDE = Paper(SamplePage("RECOVERY DOCUMENT", "KEYS + TEXT", BAND), "RECOVERY")
BACKUP = Fan("backup", (MAIN, GUIDE, SHEET, replace(SHEET, name="SHARD 2")))
A4 = BlankPapers(name="A4", width="210 mm", height="297 mm", width_mm=210, height_mm=297)
A5 = BlankPapers(name="A5", width="148 mm", height="210 mm", width_mm=148, height_mm=210)

# The room for the papers in the smallest, the usual and a large window.
SIZES = [(52, 28), (56, 30), (96, 39)]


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


def _ground(picture: Drawing) -> str:
    return picture.halves[0][0]


def _paper_rows(picture: Drawing) -> list[int]:
    """The rows that a paper is on, by the brightest colour of all."""
    brightest = max(picture.colours(), key=lambda colour: int(colour[1:3], 16))
    return [y for y, row in enumerate(picture.halves) if brightest in row]


def _sheets(count: int, needed: int) -> SheetRow:
    sheets = tuple(replace(SHEET, name=f"SHARD {number}") for number in range(1, count + 1))
    return SheetRow(MAIN, sheets, needed)


@pytest.mark.parametrize("size", SIZES)
def test_the_printed_papers_are_those_of_home(size: tuple[int, int]) -> None:
    """So nothing on them moves when the setup ends."""

    home = PageFan()
    home.fan = BACKUP
    assert _drawn(SetupPapers(), BACKUP, size=size) == _drawn(home, size=size)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("blank", [A4, A5])
def test_blank_paper_says_its_name_and_size(blank: BlankPapers, size: tuple[int, int]) -> None:
    words = "\n".join(_drawn(SetupPapers(), blank, size=size).letters)
    assert all(words.count(each) == 1 for each in (blank.name, blank.width, blank.height))


def test_a_small_paper_is_drawn_small_and_ends_where_the_others_do() -> None:
    large, small = (_paper_rows(_drawn(SetupPapers(), blank)) for blank in (A4, A5))
    assert len(small) < len(large)
    assert small[0] > large[0]
    room = 2 * 30
    assert max(small) < room - 2


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("count", [1, 2, 3, 5, 7])
def test_the_name_of_every_sheet_can_be_read(count: int, size: tuple[int, int]) -> None:
    words = "\n".join(_drawn(SetupPapers(), _sheets(count, 1), size=size).letters)
    assert [words.count(f"SHARD {number}") for number in range(1, count + 1)] == [1] * count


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
