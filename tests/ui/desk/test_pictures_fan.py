"""The papers on Home, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Iterator
from dataclasses import replace
from functools import cache, lru_cache
from itertools import combinations, groupby, product
from typing import get_args

import pytest
from textual.color import Color
from textual.containers import Container
from textual.geometry import Region

from ethernity.app.desk.pictures.fan import Arrangement, Fan, PageFan, Paper
from ethernity.app.desk.printing.page_sketch import (
    CodeSlot,
    PageSketch,
    PrintedDocument,
    page_sketch,
)
from tests.support.cells import (
    CORNER,
    DOT,
    SAMPLE_PAGE,
    TILE,
    Drawing,
    draw_together,
    drawing,
    mixed,
    stand,
)
from tests.support.samples import size_id

ORANGE = "#f2a20d"
CODES = (
    CodeSlot(x=0.47, y=0.25, width=0.36, height=0.26),
    *(CodeSlot(x=x, y=0.75, width=0.21, height=0.15) for x in (0.1, 0.4, 0.7)),
)
MAIN = Paper(replace(SAMPLE_PAGE, band=ORANGE, codes=CODES), "MAIN")
SHEET = Paper(
    replace(
        SAMPLE_PAGE,
        title="SHARD DOCUMENT",
        band=ORANGE,
        codes=(CodeSlot(x=0.34, y=0.28, width=0.32, height=0.23),),
    ),
    "SHARD 1",
)
GUIDE = Paper(replace(SAMPLE_PAGE, title="RECOVERY DOCUMENT", band=ORANGE), "RECOVERY")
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


def _draw(asked: Iterable[tuple[Fan | None, tuple[int, int]]], theme: str = "") -> list[Drawing]:
    """Draw fans in one app, each in a room of its own size."""
    views = []
    for fan, size in asked:
        papers = PageFan()
        papers.fan = fan
        views.append((papers, size))
    return draw_together(views, theme)


@cache
def _drawn(fan: Fan | None, size: tuple[int, int] = (56, 30), theme: str = "") -> Drawing:
    (picture,) = _draw([(fan, size)], theme)
    return picture


def _drawn_at(sizes: Iterable[tuple[int, int]], *fans: Fan) -> Iterator[tuple[Drawing, ...]]:
    """Draw all fans at every size in one app. For each size come the drawings of all fans."""
    pictures = iter(_draw([(fan, size) for size in sizes for fan in fans]))
    return zip(*[pictures] * len(fans), strict=True)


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


def _one(page: PageSketch, name: str = "") -> Fan:
    """A fan with nothing but this page, so that nothing covers it or makes it darker."""
    return Fan("kit", (Paper(page, name),))


def _blank(colour: str) -> Paper:
    return Paper(replace(SAMPLE_PAGE, title="", paper=colour, ink=colour, rule=None), "")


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
def _all_lying() -> dict[tuple[Arrangement, tuple[int, int]], list[set[tuple[int, int]]]]:
    papers = tuple(map(_blank, _PURE.values()))
    cases = list(product(get_args(Arrangement), ROOMS))
    pictures = _draw([(Fan(arrangement, papers), room) for arrangement, room in cases])
    seen = map(_seen, pictures)
    return {
        case: [cells[colour] for colour in _PURE.values() if colour in cells]
        for case, cells in zip(cases, seen, strict=True)
    }


def _lying(arrangement: Arrangement, size: tuple[int, int]) -> list[set[tuple[int, int]]]:
    """The half cells on which each paper can be seen, in the order in which the fan has them."""
    return _all_lying()[arrangement, size]


@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_every_line_is_as_wide_as_the_picture_and_no_paper_is_cut_off(
    arrangement: Arrangement,
) -> None:
    sizes = [*SIZES, (20, 9), (3, 2), (1, 1)]
    pictures = _drawn_at(sizes, Fan(arrangement, BACKUP.papers))
    for size, (picture,) in zip(sizes, pictures, strict=True):
        assert len(picture.letters) == size[1], size
        assert {len(line) for line in picture.letters} == {size[0]}, size
        if size in SIZES:
            edge = picture.halves[0] + picture.halves[-1]
            edge += [row[0] for row in picture.halves] + [row[-1] for row in picture.halves]
            # The desk is there, or a shadow on it. Every paper is brighter than that.
            assert max(int(colour[1:3], 16) for colour in edge) < 0x20, size


def test_without_papers_nothing_is_drawn() -> None:
    assert len(_drawn(None).colours()) == 1


@pytest.mark.parametrize(("width_mm", "height_mm"), [(210, 297), (216, 279), (148, 210)])
def test_a_paper_has_the_proportions_of_the_real_one(width_mm: float, height_mm: float) -> None:
    page = replace(SAMPLE_PAGE, paper="#fbf6ef", width_mm=width_mm, height_mm=height_mm)
    _, _, width, height = _around(_cells_of(_drawn(_one(page)), "#fbf6ef"))
    assert height / width == pytest.approx(height_mm / width_mm, abs=0.05)


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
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


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_papers_of_one_row_have_their_tops_on_one_line(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    papers = _lying(arrangement, room)
    assert len({_around(papers[number]).y for number in _TOPS[arrangement]}) == 1


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
@pytest.mark.parametrize("arrangement", get_args(Arrangement))
def test_the_small_papers_end_on_the_bottom_line_of_the_large_one(
    arrangement: Arrangement, room: tuple[int, int]
) -> None:
    papers = _lying(arrangement, room)
    assert len({_around(papers[number]).bottom for number in _FEET[arrangement]}) == 1


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
def test_the_second_sheet_looks_out_behind_the_first(room: tuple[int, int]) -> None:
    _, _, first, second = map(_around, _lying("backup", room))
    # Above it and to the right of it, and less than half of it can be seen.
    assert second.size == first.size
    assert first.x < second.x < first.right
    assert first.y - first.height // 2 < second.y < first.y
    assert len(_lying("backup", room)[3]) < second.area / 2


def test_the_older_update_looks_out_by_its_band_only() -> None:
    paper, band = "#ff0000", "#0000ff"
    older = Paper(replace(SAMPLE_PAGE, title="OLDER UPDATE", band=band, paper=paper), "OLDER")
    others = [_blank("#00ff00")] * 2
    pictures = _drawn_at(ROOMS, Fan("rebuild", (*others, older, _blank("#ffff00"))))
    for room, (picture,) in zip(ROOMS, pictures, strict=True):
        seen = _seen(picture)
        shown, newer = _around(seen[band]), _around(seen["#ffff00"])
        assert (shown.x, shown.width) == (newer.x, newer.width), room
        assert shown.bottom == newer.y, room
        assert "OLDER" not in "\n".join(picture.letters), room


@pytest.mark.parametrize("arrangement", _LOOKS_OUT)
def test_a_paper_that_only_looks_out_has_no_name(arrangement: Arrangement) -> None:
    """Not even a part of its name stands beside the paper in front of it."""

    behind, _ = _LOOKS_OUT[arrangement]

    def with_paper(paper: Paper) -> Fan:
        papers = [SHEET] * 4
        papers[behind] = paper
        return Fan(arrangement, tuple(papers))

    # A name this long would reach the part of the paper that can be seen.
    long_name = with_paper(replace(SHEET, name="LONGEST NAME"))
    no_name = with_paper(Paper(replace(SAMPLE_PAGE, title="", band=ORANGE), ""))
    pictures = _drawn_at(ROOMS, long_name, no_name)
    for room, (named, nameless) in zip(ROOMS, pictures, strict=True):
        assert named.letters == nameless.letters, room
        assert "SHARD" in "\n".join(named.letters), room


def test_a_shadow_is_one_half_cell_wide_to_the_right_and_below() -> None:
    pictures = _drawn_at(ROOMS, Fan("kit", (_blank("#ff0000"),)))
    for room, (picture,) in zip(ROOMS, pictures, strict=True):
        ground = picture.halves[0][0]
        paper = _around(_cells_of(picture, "#ff0000"))
        (shadow,) = picture.colours() - {ground, "#ff0000"}
        assert int(shadow[1:3], 16) < int(ground[1:3], 16), room
        assert _cells_of(picture, shadow) == {
            *((paper.right, y) for y in range(paper.y + 1, paper.bottom + 1)),
            *((x, paper.bottom) for x in range(paper.x + 1, paper.right + 1)),
        }, room


def test_the_colours_of_a_paper_are_those_of_its_design() -> None:
    band, paper, ink, rule = "#224466", "#fbf6ef", "#0b1a26", "#2b3f46"
    page = replace(SAMPLE_PAGE, band=band, paper=paper, ink=ink, rule=rule, codes=CODES)
    codes = {mixed(paper, ink, part) for part in (TILE, DOT, CORNER)}
    assert {band, paper, mixed(paper, rule, 0.4), *codes} <= _drawn(_one(page)).colours()
    assert paper not in _drawn(BACKUP).colours()


def test_only_a_page_with_a_band_shows_one() -> None:
    plain = replace(MAIN, page=replace(SAMPLE_PAGE, codes=CODES))
    assert ORANGE in _drawn(Fan("kit", (MAIN,))).colours()
    assert ORANGE not in _drawn(Fan("kit", (plain,))).colours()


@pytest.mark.parametrize(
    "page", [MAIN.page, SENTINEL, LEDGER], ids=["sample", "sentinel", "ledger"]
)
def test_a_paper_says_its_title_and_nothing_else(page: PageSketch) -> None:
    """No words stand on the band, and there is no second line below the title."""
    sizes = [(24, 18), *ROOMS]
    for size, (picture,) in zip(sizes, _drawn_at(sizes, _one(page, "MAIN")), strict=True):
        title = page.title if _around(_lit(picture)).width >= WIDE else "MAIN"
        assert " ".join(picture.letters).split() == title.split(), size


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
    assert "".join(_drawn(_one(replace(SAMPLE_PAGE, title=title))).letters).strip() == shown


@pytest.mark.parametrize("page", [SENTINEL, LEDGER], ids=["sentinel", "ledger"])
def test_a_wide_page_of_a_design_is_drawn_as_it_is_printed(page: PageSketch) -> None:
    sizes = [(45, 33), (56, 30), (90, 40)]
    pictures = _drawn_at(sizes, _one(page, "MAIN"), _one(replace(page, marks=()), "MAIN"))
    for size, (picture, without_marks) in zip(sizes, pictures, strict=True):
        area = _around(_lit(picture))
        assert area.width >= WIDE, size
        assert page.title in "\n".join(picture.letters), size
        first = set(picture.halves[area.y][area.x : area.right])
        assert first == {page.band or page.paper}, size
        # The codes are a light tile with darker corners. Nothing is as dark as the ink.
        assert page.paper is not None and page.ink is not None
        of_codes = {mixed(page.paper, page.ink, part) for part in (TILE, CORNER)}
        assert of_codes <= picture.colours(), size
        assert page.ink not in picture.colours(), size
        # Without what the design prints beside them it is another drawing.
        assert picture.halves != without_marks.halves, size


@pytest.mark.parametrize("page", [SENTINEL, LEDGER], ids=["sentinel", "ledger"])
def test_a_narrow_page_of_a_design_is_drawn_simply(page: PageSketch) -> None:
    sizes = [(18, 14), (27, 20)]
    pictures = _drawn_at(sizes, _one(page, "MAIN"), _one(replace(page, marks=()), "MAIN"))
    for size, (picture, without_marks) in zip(sizes, pictures, strict=True):
        area = _around(_lit(picture))
        assert area.width < WIDE, size
        assert "".join(picture.letters).split() == ["MAIN"], size
        assert page.paper is not None and page.rule is not None
        top = page.band or page.paper
        rows = [set(row[area.x : area.right]) for row in picture.halves[area.y : area.y + 5]]
        # The band, the line of the name and the rule. All of them go from edge to edge.
        ruled = mixed(page.paper, page.rule, 0.4)
        assert rows == [{top}] * 2 + [{page.paper}] * 2 + [{ruled}], size
        assert picture == without_marks, size


def test_the_papers_have_no_page_numbers() -> None:
    for (picture,) in _drawn_at(SIZES, BACKUP):
        text = "\n".join(picture.letters)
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
    dark = {mixed("#ffffff", "#000000", part) for part in (DOT, CORNER)}
    sizes = (*SIZES, (110, 48))
    pictures = _drawn_at(sizes, *map(_one, (MAIN.page, SHEET.page, SENTINEL)))
    for size, of_pages in zip(sizes, pictures, strict=True):
        for picture in of_pages:
            assert dark & picture.colours(), size
            rows = ["".join("#" if c in dark else " " for c in r) for r in picture.halves]
            for y in range(len(rows) - 6):
                for x in range(size[0] - 6):
                    square = [row[x : x + 7] for row in rows[y : y + 7]]
                    hollow = [square[0], *(f"{r[0]}     {r[-1]}" for r in square[1:-1]), square[-1]]
                    assert hollow != ring, size


def test_every_code_of_the_page_is_drawn() -> None:
    kit = tuple(
        CodeSlot(x=x, y=y, width=0.24, height=0.17)
        for y in (0.21, 0.43, 0.65)
        for x in (0.09, 0.38, 0.67)
    )
    picture = _drawn(_one(replace(SAMPLE_PAGE, title="RECOVERY KIT", codes=kit)))
    tiles = _cells_of(picture, *(mixed("#ffffff", "#000000", part) for part in (TILE, CORNER)))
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
