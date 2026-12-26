"""The papers on Home, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable
from dataclasses import replace
from functools import lru_cache
from itertools import combinations, groupby
from typing import get_args

import pytest
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region

from ethernity.app.desk.pictures import Arrangement, Fan, PageFan, Paper, PrintedPage
from ethernity.tasks.page_sketch import PageSketch, PrintedDocument, page_sketch
from tests.support.desk import Band, CodeSlot, Drawing, SamplePage, drawing
from tests.support.desk_sampler import stand

ORANGE = "#f2a20d"
BAND = Band(ORANGE)
CODES = (
    CodeSlot(0.47, 0.25, 0.36, 0.26),
    *(CodeSlot(x, 0.75, 0.21, 0.15) for x in (0.1, 0.4, 0.7)),
)
MAIN = Paper(SamplePage(band=BAND, codes=CODES), "MAIN")
SHEET = Paper(
    SamplePage("SHARD DOCUMENT", band=BAND, codes=(CodeSlot(0.34, 0.28, 0.32, 0.23),)), "SHARD 1"
)
GUIDE = Paper(SamplePage("RECOVERY DOCUMENT", band=BAND), "RECOVERY")
PLAIN = Paper(page_sketch("no such design", "A4", PrintedDocument("kit", "kit")), "KIT")
BACKUP = Fan("backup", (MAIN, GUIDE, SHEET, replace(SHEET, name="SHARD 2")))
# Pages as two designs print them: one with a band, one without.
SENTINEL, LEDGER = (
    page_sketch(design, "A4", PrintedDocument("backup")) for design in ("sentinel", "ledger")
)

# The room for the papers on Home in the smallest, the usual and a large window.
SIZES = [(52, 28), (56, 30), (96, 39)]
# Where the papers lie is looked at in larger windows too.
ROOMS = [*SIZES, (90, 40), (104, 55)]
# From this width on a paper is drawn as it is printed.
WIDE = 22
# How much of the ink the light tile of a code has, a loose dot in it, and its three corners.
TILE, DOT, CORNER = 0.1, 0.36, 0.62

# Papers of one colour each, so that every half cell tells which paper it belongs to.
_PURE = {(1, 0, 0): "#ff0000", (0, 1, 0): "#00ff00", (0, 0, 1): "#0000ff", (1, 1, 0): "#ffff00"}
# These lie in one row at the top, and these end where the large paper ends.
_TOPS: dict[Arrangement, tuple[int, ...]] = {
    "backup": (0, 1),
    "restore": (0, 1),
    "add_files": (0, 2),
    "replace": (0, 1, 2),
    "rebuild": (0, 1),
    "kit": (0, 1),
}
_FEET: dict[Arrangement, tuple[int, ...]] = {
    "backup": (0, 2),
    "restore": (0, 2),
    "add_files": (1, 2),
    "replace": (0, 1, 2),
    "rebuild": (0, 3),
    "kit": (0, 1),
}
# The only papers that look out from behind another one, and the one in front of them.
_LOOKS_OUT: dict[Arrangement, tuple[int, int]] = {"backup": (3, 2), "rebuild": (2, 3)}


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


def _cells_of(picture: Drawing, *colours: str) -> set[tuple[int, int]]:
    return {
        (x, y) for y, row in enumerate(picture.halves) for x, c in enumerate(row) if c in colours
    }


def _around(cells: Iterable[tuple[int, int]]) -> Region:
    columns, rows = zip(*cells, strict=True)
    return Region.from_corners(min(columns), min(rows), max(columns) + 1, max(rows) + 1)


def _lit(picture: Drawing) -> set[tuple[int, int]]:
    """The half cells of all papers. The desk and the shadows on it are darker than any of them."""
    return _cells_of(picture, *(c for c in picture.colours() if max(_parts(c)) >= 0x30))


def _parts(colour: str) -> tuple[int, int, int]:
    return Color.parse(colour).rgb


def _mix(paper: str, ink: str, part: float) -> str:
    return Color.parse(paper).blend(Color.parse(ink), part).hex.lower()


def _one(page: PrintedPage, name: str = "") -> Fan:
    """A fan with nothing but this page, so that nothing covers it or makes it darker."""
    return Fan("kit", (Paper(page, name),))


def _blank(colour: str) -> Paper:
    return Paper(SamplePage("", paper=colour, ink=colour, rule=None), "")


def _pure(colour: str) -> str | None:
    """The paper that a half cell belongs to, also when it is darker or in a shadow."""
    parts = _parts(colour)
    if max(parts) < 0x30:
        return None
    red, green, blue = (int(part > max(parts) / 2) for part in parts)
    return _PURE[red, green, blue]


def _seen(picture: Drawing) -> dict[str, set[tuple[int, int]]]:
    """The half cells of each pure colour that is in a drawing."""
    seen: dict[str, set[tuple[int, int]]] = {}
    for y, row in enumerate(picture.halves):
        for x, colour in enumerate(row):
            if pure := _pure(colour):
                seen.setdefault(pure, set()).add((x, y))
    return seen


@lru_cache
def _lying(arrangement: Arrangement, size: tuple[int, int]) -> list[set[tuple[int, int]]]:
    """The half cells on which each paper can be seen, in the order in which the fan has them."""
    seen = _seen(_drawn(Fan(arrangement, tuple(map(_blank, _PURE.values()))), size))
    return [seen[colour] for colour in _PURE.values() if colour in seen]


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
    _, _, width, height = _around(_cells_of(_drawn(_one(page)), "#fbf6ef"))
    assert height / width == pytest.approx(height_mm / width_mm, abs=0.05)


@pytest.mark.parametrize("room", ROOMS)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_no_paper_lies_on_another_one_but_the_two_that_look_out(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    papers = _lying(arrangement, room)
    assert len(papers) >= 2
    looks_out = _LOOKS_OUT.get(arrangement)
    for number, cells in enumerate(papers):
        if looks_out is None or number != looks_out[0]:
            paper = _around(cells)
            # All of it can be seen, and it has the proportions of a whole page.
            assert len(cells) == paper.area
            assert paper.height == pytest.approx(paper.width * 297 / 210, abs=1)
    for one, other in combinations(range(len(papers)), 2):
        if looks_out is None or {one, other} != set(looks_out):
            assert not _around(papers[one]).overlaps(_around(papers[other]))


@pytest.mark.parametrize("room", ROOMS)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_papers_of_one_row_have_their_tops_on_one_line(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    papers = _lying(arrangement, room)
    assert len({_around(papers[number]).y for number in _TOPS[arrangement]}) == 1


@pytest.mark.parametrize("room", ROOMS)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_the_small_papers_end_on_the_bottom_line_of_the_large_one(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    papers = _lying(arrangement, room)
    assert len({_around(papers[number]).bottom for number in _FEET[arrangement]}) == 1


@pytest.mark.parametrize("room", ROOMS)
def test_the_second_sheet_looks_out_behind_the_first(room: tuple[int, int]) -> None:
    _, _, first, second = map(_around, _lying("backup", room))
    # Above it and to the right of it, and less than half of it can be seen.
    assert second.size == first.size
    assert first.x < second.x < first.right
    assert first.y - first.height // 2 < second.y < first.y
    assert len(_lying("backup", room)[3]) < second.area / 2


@pytest.mark.parametrize("room", ROOMS)
def test_the_older_update_looks_out_by_its_band_only(room: tuple[int, int]) -> None:
    paper, band = "#ff0000", "#0000ff"
    older = Paper(SamplePage("OLDER UPDATE", Band(band), paper=paper), "OLDER")
    others = [_blank("#00ff00")] * 2
    picture = _drawn(Fan("rebuild", (*others, older, _blank("#ffff00"))), room)
    seen = _seen(picture)
    shown, newer = _around(seen[band]), _around(seen["#ffff00"])
    assert (shown.x, shown.width) == (newer.x, newer.width)
    assert shown.bottom == newer.y
    assert "OLDER" not in "\n".join(picture.letters)


@pytest.mark.parametrize("room", ROOMS)
@pytest.mark.parametrize("arrangement", _LOOKS_OUT)
def test_a_paper_that_only_looks_out_has_no_name(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    """Not even a part of its name stands beside the paper in front of it."""

    behind, _ = _LOOKS_OUT[arrangement]

    def letters(paper: Paper) -> list[str]:
        papers = [SHEET] * 4
        papers[behind] = paper
        return _drawn(Fan(arrangement, tuple(papers)), room).letters

    # A name this long would reach the part of the paper that can be seen.
    named = letters(replace(SHEET, name="LONGEST NAME"))
    assert named == letters(Paper(SamplePage("", band=BAND), ""))
    assert "SHARD" in "\n".join(named)


@pytest.mark.parametrize("room", ROOMS)
def test_a_shadow_is_one_half_cell_wide_to_the_right_and_below(room: tuple[int, int]) -> None:
    picture = _drawn(Fan("kit", (_blank("#ff0000"),)), room)
    ground = picture.halves[0][0]
    paper = _around(_cells_of(picture, "#ff0000"))
    (shadow,) = picture.colours() - {ground, "#ff0000"}
    assert int(shadow[1:3], 16) < int(ground[1:3], 16)
    assert _cells_of(picture, shadow) == {
        *((paper.right, y) for y in range(paper.y + 1, paper.bottom + 1)),
        *((x, paper.bottom) for x in range(paper.x + 1, paper.right + 1)),
    }


def test_the_colours_of_a_paper_are_those_of_its_design() -> None:
    band, paper, ink, rule = "#224466", "#fbf6ef", "#0b1a26", "#2b3f46"
    page = SamplePage(band=Band(band), paper=paper, ink=ink, rule=rule, codes=CODES)
    codes = {_mix(paper, ink, part) for part in (TILE, DOT, CORNER)}
    assert {band, paper, _mix(paper, rule, 0.4), *codes} <= _drawn(_one(page)).colours()
    assert paper not in _drawn(BACKUP).colours()


def test_only_a_page_with_a_band_shows_one() -> None:
    plain = replace(MAIN, page=SamplePage(codes=CODES))
    assert ORANGE in _drawn(Fan("kit", (MAIN,))).colours()
    assert ORANGE not in _drawn(Fan("kit", (plain,))).colours()


@pytest.mark.parametrize("size", [(24, 18), *ROOMS])
@pytest.mark.parametrize(
    "page", [MAIN.page, SENTINEL, LEDGER], ids=["sample", "sentinel", "ledger"]
)
def test_a_paper_says_its_title_and_nothing_else(page: PrintedPage, size: tuple[int, int]) -> None:
    """No words stand on the band, and there is no second line below the title."""
    picture = _drawn(_one(page, "MAIN"), size)
    title = page.title if _around(_lit(picture)).width >= WIDE else "MAIN"
    assert " ".join(picture.letters).split() == title.split()


def test_a_paper_beside_the_large_one_says_its_short_name_until_it_is_drawn_as_printed() -> None:
    usual, larger = ("\n".join(_drawn(BACKUP, *size).letters) for size in ((), ((104, 55),)))
    for letters in (usual, larger):
        for words in ("MAIN DOCUMENT", "RECOVERY", "SHARD 1"):
            assert words in letters
        for words in ("SHARD DOCUMENT", "RECOVERY DOCUMENT"):
            assert words not in letters
    # From 40 columns on, the papers beside are drawn as they are printed, with their titles.
    large = "\n".join(_drawn(BACKUP, (170, 95)).letters)
    for words in ("MAIN DOCUMENT", "SHARD DOCUMENT", "RECOVERY DOCUMENT"):
        assert words in large


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        ("RECOVERY KEYS + REALLYLONGWORDSTHATARECUT", "RECOVERY KEYS"),
        ("UPDATE 03 | ORIGINAL BACKUP ID: 8D44F1290A1B2C3D", "UPDATE 03"),
        ("ONEWORDTHATISMUCHLONGERTHANTHEPAGEITSTANDSON", ""),
    ],
)
def test_a_title_that_is_too_long_ends_after_a_whole_word(title: str, shown: str) -> None:
    assert "".join(_drawn(_one(SamplePage(title))).letters).strip() == shown


@pytest.mark.parametrize("size", [(45, 33), (56, 30), (90, 40)])
@pytest.mark.parametrize("page", [SENTINEL, LEDGER], ids=["sentinel", "ledger"])
def test_a_wide_page_of_a_design_is_drawn_as_it_is_printed(
    page: PageSketch, size: tuple[int, int]
) -> None:
    picture = _drawn(_one(page, "MAIN"), size)
    area = _around(_lit(picture))
    assert area.width >= WIDE
    assert page.title in "\n".join(picture.letters)
    first = set(picture.halves[area.y][area.x : area.right])
    assert first == {page.paper if page.band is None else page.band.fill}
    # The codes are a light tile with darker corners. Nothing is as dark as the ink.
    assert page.paper is not None and page.ink is not None
    assert {_mix(page.paper, page.ink, part) for part in (TILE, CORNER)} <= picture.colours()
    assert page.ink not in picture.colours()
    # Without what the design prints beside them it is another drawing.
    assert picture.halves != _drawn(_one(replace(page, marks=()), "MAIN"), size).halves


@pytest.mark.parametrize("size", [(18, 14), (27, 20)])
@pytest.mark.parametrize("page", [SENTINEL, LEDGER], ids=["sentinel", "ledger"])
def test_a_narrow_page_of_a_design_is_drawn_simply(page: PageSketch, size: tuple[int, int]) -> None:
    picture = _drawn(_one(page, "MAIN"), size)
    area = _around(_lit(picture))
    assert area.width < WIDE
    assert "".join(picture.letters).split() == ["MAIN"]
    assert page.paper is not None and page.rule is not None
    top = page.paper if page.band is None else page.band.fill
    rows = [set(row[area.x : area.right]) for row in picture.halves[area.y : area.y + 5]]
    # The band, the line of the name and the rule. All of them go from edge to edge.
    assert rows == [{top}] * 2 + [{page.paper}] * 2 + [{_mix(page.paper, page.rule, 0.4)}]
    assert picture == _drawn(_one(replace(page, marks=()), "MAIN"), size)


def test_the_papers_have_no_page_numbers() -> None:
    for size in SIZES:
        text = "\n".join(_drawn(BACKUP, size).letters)
        assert not re.search(r"\d\s*/\s*\d|PAGE", text)


def test_papers_further_back_are_only_a_little_darker() -> None:
    picture = _drawn(Fan("backup", tuple(map(_blank, _PURE.values()))))
    main, guide, first, second = (
        max(max(_parts(picture.halves[y][x])) for x, y in cells)
        for cells in _lying("backup", (56, 30))
    )
    assert 0.85 * 255 < guide < second < first < main == 255


def test_a_paper_throws_a_shadow_on_the_one_behind_it() -> None:
    picture = _drawn(Fan("backup", tuple(map(_blank, _PURE.values()))))
    _, _, first, second = _lying("backup", (56, 30))
    in_front, behind = _around(first), _around(second)
    lit = picture.halves[behind.y][behind.x]
    darker = {(x, y) for x, y in second if picture.halves[y][x] != lit}
    assert darker == {(in_front.right, y) for y in range(in_front.y + 1, behind.bottom)}
    assert all(max(_parts(picture.halves[y][x])) < max(_parts(lit)) for x, y in darker)


def test_a_backup_without_sheets_shows_none() -> None:
    text = "\n".join(_drawn(Fan("backup", (MAIN, GUIDE))).letters)
    assert "RECOVERY" in text
    assert "SHARD" not in text


def test_a_code_can_never_be_scanned() -> None:
    """Around the three corners of a real code runs a ring 7 wide. Here is none, at any size."""
    ring = ["#######", *["#     #"] * 5, "#######"]
    dark = {_mix("#ffffff", "#000000", part) for part in (DOT, CORNER)}
    for size in (*SIZES, (110, 48)):
        for page in (MAIN.page, SHEET.page, SENTINEL):
            picture = _drawn(_one(page), size)
            assert dark & picture.colours()
            rows = ["".join("#" if c in dark else " " for c in r) for r in picture.halves]
            for y in range(len(rows) - 6):
                for x in range(size[0] - 6):
                    square = [row[x : x + 7] for row in rows[y : y + 7]]
                    hollow = [square[0], *(f"{r[0]}     {r[-1]}" for r in square[1:-1]), square[-1]]
                    assert hollow != ring


def test_every_code_of_the_page_is_drawn() -> None:
    kit = tuple(CodeSlot(x, y, 0.24, 0.17) for y in (0.21, 0.43, 0.65) for x in (0.09, 0.38, 0.67))
    picture = _drawn(_one(SamplePage("RECOVERY KIT", codes=kit)))
    tiles = _cells_of(picture, *(_mix("#ffffff", "#000000", part) for part in (TILE, CORNER)))
    # Nine codes in three rows: from top to bottom and across they come and go three times.
    for taken in ({y for _, y in tiles}, {x for x, _ in tiles}):
        runs = [there for there, _ in groupby(range(max(taken) + 1), key=taken.__contains__)]
        assert runs.count(True) == 3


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
