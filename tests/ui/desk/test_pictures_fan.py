"""The papers on Home, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import get_args

import pytest
from textual.containers import Container

from ethernity.app.desk.pictures import Arrangement, Fan, PageFan, Paper
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from tests.support.desk import Band, CodeSlot, Drawing, SamplePage, drawing
from tests.support.desk_sampler import stand

ORANGE = "#f2a20d"
BAND = Band(ORANGE, ("RESTRICTED", "OFFLINE HANDLING ONLY", "DO NOT UPLOAD"), "#101010")
CODES = (
    CodeSlot(0.47, 0.25, 0.36, 0.26),
    *(CodeSlot(x, 0.75, 0.21, 0.15) for x in (0.1, 0.4, 0.7)),
)
MAIN = Paper(SamplePage(subtitle="PASSPHRASE-PROTECTED PAYLOAD", band=BAND, codes=CODES), "MAIN")
SHEET = Paper(
    SamplePage("SHARD DOCUMENT", band=BAND, codes=(CodeSlot(0.34, 0.28, 0.32, 0.23),)), "SHARD 1"
)
GUIDE = Paper(SamplePage("RECOVERY DOCUMENT", "KEYS + TEXT FALLBACK", BAND), "RECOVERY")
PLAIN = Paper(page_sketch("no such design", "A4", PrintedDocument("kit", "kit")), "KIT")
BACKUP = Fan("backup", (MAIN, GUIDE, SHEET, replace(SHEET, name="SHARD 2")))

# The room for the papers on Home in the smallest, the usual and a large window.
SIZES = [(52, 28), (56, 30), (96, 39)]


def _drawn(fan: Fan | None, size: tuple[int, int] = (56, 30), theme: str = "") -> Drawing:
    async def run() -> Drawing:
        papers = PageFan()
        papers.fan = fan
        width, height = size
        async with stand(Container(papers), size=(max(width, 116), max(height + 1, 34))) as opened:
            papers.styles.width, papers.styles.height = width, height
            if theme:
                opened.desk.app.theme = theme
            await opened.pilot.pause()
            assert papers.size == size
            return drawing(papers)

    return asyncio.run(run())


def _rows_of(colour: str, picture: Drawing) -> list[int]:
    return [y for y, row in enumerate(picture.halves) if colour in row]


def _box(colour: str, picture: Drawing) -> tuple[int, int]:
    """How wide and how high a paper is, by the parts of it that nothing covers."""
    columns = [x for row in picture.halves for x, c in enumerate(row) if c == colour]
    rows = _rows_of(colour, picture)
    return max(columns) - min(columns) + 1, max(rows) - min(rows) + 1


@pytest.mark.parametrize("size", [*SIZES, (20, 9), (3, 2), (1, 1)])
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_every_line_is_as_wide_as_the_picture(
    arrangement: Arrangement, size: tuple[int, int]
) -> None:
    picture = _drawn(Fan(arrangement, BACKUP.papers), size)
    assert len(picture.letters) == size[1]
    assert {len(line) for line in picture.letters} == {size[0]}


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_no_paper_is_cut_off_at_the_edge(arrangement: Arrangement, size: tuple[int, int]) -> None:
    picture = _drawn(Fan(arrangement, BACKUP.papers), size)
    edge = picture.halves[0] + picture.halves[-1]
    edge += [row[0] for row in picture.halves] + [row[-1] for row in picture.halves]
    # The desk is there, or a shadow on it. Every paper is brighter than that.
    assert max(int(colour[1:3], 16) for colour in edge) < 0x20


def test_without_papers_nothing_is_drawn() -> None:
    assert len(_drawn(None).colours()) == 1


@pytest.mark.parametrize(("width_mm", "height_mm"), [(210, 297), (216, 279), (148, 210)])
def test_a_paper_has_the_proportions_of_the_real_one(width_mm: float, height_mm: float) -> None:
    page = SamplePage(paper="#fbf6ef", width_mm=width_mm, height_mm=height_mm)
    width, height = _box("#fbf6ef", _drawn(Fan("kit", (Paper(page, "KIT"),))))
    assert height / width == pytest.approx(height_mm / width_mm, abs=0.05)


def test_the_colours_of_a_paper_are_those_of_its_design() -> None:
    page = SamplePage(
        band=Band("#224466", ("KEEP SECURE",), "#eeddcc"),
        subtitle="SECOND LINE",
        subtitle_ink="#9c7f49",
        paper="#fbf6ef",
        ink="#0b1a26",
        rule="#2b3f46",
        codes=CODES,
    )
    picture = _drawn(Fan("kit", (Paper(page, "KIT"),)))
    assert {"#224466", "#fbf6ef", "#0b1a26", "#2b3f46"} <= picture.colours()
    assert "#fbf6ef" not in _drawn(BACKUP).colours()


def test_only_a_page_with_a_band_shows_one() -> None:
    plain = replace(MAIN, page=SamplePage(codes=CODES))
    assert ORANGE in _drawn(Fan("kit", (MAIN,))).colours()
    assert ORANGE not in _drawn(Fan("kit", (plain,))).colours()


def test_a_band_says_the_longest_of_its_phrases_that_fits() -> None:
    assert "OFFLINE HANDLING ONLY" in "\n".join(_drawn(Fan("kit", (MAIN,))).letters)
    short = Band(ORANGE, ("KEEP SECURE", "a phrase that is far too long for any page"), "#101010")
    page = replace(MAIN, page=SamplePage(band=short))
    assert "KEEP SECURE" in "\n".join(_drawn(Fan("kit", (page,))).letters)


def test_a_wide_paper_says_its_title_and_a_narrow_one_its_short_name() -> None:
    usual = "\n".join(_drawn(BACKUP).letters)
    for words in ("MAIN DOCUMENT", "PASSPHRASE-PROTECTED", "RECOVERY", "SHARD 1", "SHARD 2"):
        assert words in usual
    for words in ("PAYLOAD", "SHARD DOCUMENT", "RECOVERY DOCUMENT"):
        assert words not in usual
    large = "\n".join(_drawn(BACKUP, (110, 44)).letters)
    assert "PASSPHRASE-PROTECTED PAYLOAD" in large


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("KEYS + REALLYLONGWORDSTHATARECUT", "KEYS "),
        ("UPDATE 03 | ORIGINAL BACKUP ID: 8D44F1290A1B2C3D", "UPDATE 03 "),
        ("ONEWORDTHATISMUCHLONGERTHANTHEPAGEITSTANDSON", "  "),
    ],
)
def test_a_line_that_is_too_long_ends_after_a_whole_word(line: str, shown: str) -> None:
    letters = _drawn(Fan("kit", (Paper(SamplePage("TITLE", line), "T"),))).letters
    (title,) = [y for y, row in enumerate(letters) if "TITLE" in row]
    start = letters[title].index("TITLE")
    below = letters[title + 1][start:]
    assert below.startswith(shown)
    assert below[len(shown) :].strip() == ""


def test_the_papers_have_no_page_numbers() -> None:
    for size in SIZES:
        text = "\n".join(_drawn(BACKUP, size).letters)
        assert not re.search(r"\d\s*/\s*\d|PAGE", text)


def test_papers_further_back_are_darker() -> None:
    picture = _drawn(BACKUP)
    brightness = [
        int(_colour_right_of(name, picture)[1:3], 16)
        for name in ("RECOVERY", "SHARD 1", "SHARD 2", "MAIN DOCUMENT")
    ]
    assert brightness == sorted(brightness)
    assert len(set(brightness)) == 4
    assert brightness[-1] == 255


def _colour_right_of(words: str, picture: Drawing) -> str:
    (row,) = [y for y, line in enumerate(picture.letters) if words in line]
    return picture.halves[2 * row][picture.letters[row].index(words) + len(words)]


def test_a_paper_throws_a_shadow_on_the_one_behind_it() -> None:
    alone = _drawn(Fan("backup", (MAIN,))).colours()
    ground = _drawn(None).halves[0][0]
    shadows = {c for c in alone if int(c[1:], 16) < int(ground[1:], 16) and c != "#000000"}
    assert len(shadows) == 1
    # On another paper the shadow has another colour than on the desk.
    assert len(_drawn(BACKUP).colours()) > len(_drawn(Fan("backup", (MAIN, GUIDE))).colours())


def test_a_backup_without_sheets_shows_none() -> None:
    text = "\n".join(_drawn(Fan("backup", (MAIN, GUIDE))).letters)
    assert "RECOVERY" in text
    assert "SHARD" not in text


def test_a_code_can_never_be_scanned() -> None:
    """Around the three corners of a real code runs a ring 7 wide. Here is none, at any size."""
    ring = ["#######", *["#     #"] * 5, "#######"]
    for size in (*SIZES, (110, 48)):
        for papers in ((MAIN,), (SHEET,)):
            picture = _drawn(Fan("kit", papers), size)
            rows = ["".join("#" if c == "#000000" else " " for c in r) for r in picture.halves]
            for y in range(len(rows) - 6):
                for x in range(size[0] - 6):
                    square = [row[x : x + 7] for row in rows[y : y + 7]]
                    hollow = [square[0], *(f"{r[0]}     {r[-1]}" for r in square[1:-1]), square[-1]]
                    assert hollow != ring


def test_every_code_of_the_page_is_drawn() -> None:
    kit = tuple(CodeSlot(x, y, 0.24, 0.17) for y in (0.21, 0.43, 0.65) for x in (0.09, 0.38, 0.67))
    picture = _drawn(Fan("kit", (Paper(SamplePage("RECOVERY KIT", codes=kit), "KIT"),)))
    # Nine codes in three rows: from top to bottom black comes and goes three times.
    rows = [row.count("#000000") > 5 for row in picture.halves[8:]]
    starts = sum(now and not before for before, now in zip([False, *rows], rows, strict=False))
    assert starts >= 3


def test_a_page_without_facts_shows_only_its_name_in_the_colours_of_the_theme() -> None:
    async def run() -> None:
        papers = PageFan()
        papers.fan = Fan("kit", (PLAIN,))
        async with stand(Container(papers)) as opened:
            picture = drawing(papers)
            assert "RECOVERY KIT" in "\n".join(picture.letters)
            assert opened.desk.app.get_css_variables()["paper"].lower() in picture.colours()

    asyncio.run(run())


def test_the_papers_change_when_other_ones_are_shown() -> None:
    async def run() -> None:
        papers = PageFan()
        papers.fan = BACKUP
        async with stand(Container(papers)) as opened:
            assert opened.desk.sees("SHARD 1")
            papers.fan = Fan("kit", (PLAIN,))
            await opened.desk.until(lambda: opened.desk.sees("RECOVERY KIT"), "the kit")
            assert not opened.desk.sees("SHARD 1")

    asyncio.run(run())


def test_the_ground_between_the_papers_follows_the_theme() -> None:
    assert _drawn(BACKUP).halves[0][0] != _drawn(BACKUP, theme="textual-light").halves[0][0]
