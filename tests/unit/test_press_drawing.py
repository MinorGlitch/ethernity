"""The pages of a run in their places, read from the cells they draw."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from itertools import combinations
from math import ceil
from typing import get_args
from unittest.mock import patch

import pytest
from hypothesis import given, settings as run_settings, strategies as st
from textual.geometry import Region

from ethernity.app.desk.pictures.press import GridLayout, PageGrid, PdfPlaces, grid_layout
from ethernity.app.desk.pictures.wall import PaperState
from tests.support.cells import (
    EVERY_ROOM,
    LARGE_ROOM,
    LONG,
    PAGE,
    PAPER,
    SMALL_ROOM,
    USUAL_ROOM,
    Cells,
    OpenStand,
    brightness,
    draw,
    drawing,
    hex_of,
    on_screen,
    pile,
    text_of,
    words_of,
)
from tests.support.runs import HeldClock
from tests.support.samples import size_id

pytestmark = pytest.mark.slow

RATIO = PAGE.height_mm / PAGE.width_mm
# Also the room in windows of 160x45 and 300x90.
ROOMS = [*EVERY_ROOM, (105, 38), (245, 83)]
TINY = [(40, 15), (20, 8), (8, 4), (3, 2), (1, 1)]
PLANS = {
    "one page": (1,),
    "usual": (9, 32, 2, 1, 1, 1),
    "600 pages": (600,),
    "600 pages in two": (300, 300),
    "16 shards": (1,) * 16,
    "300 pages": (300,),
    "guide and shards": (14, 54, 2, *(1,) * 32),
}


# Where the pages are


def _layout(pages: tuple[int, ...], room: tuple[int, int]) -> GridLayout:
    return grid_layout(pages, (9,) * len(pages), RATIO, *room)


def _pages_of_groups(layout: GridLayout, pages: tuple[int, ...]) -> list[int]:
    """How many pages each group has. Several PDFs of one page can be in one group."""

    left, counts = list(pages), []
    for pdfs in layout.pdfs:
        members, left = left[:pdfs], left[pdfs:]
        assert pdfs == 1 or set(members) == {1}
        counts.append(sum(members))
    # No page is left out.
    assert not left
    return counts


def _places(layout: GridLayout, pages: tuple[int, ...]) -> list[list[Region]]:
    """The half cells of every place, for each group."""

    halves = max(1, round(layout.columns * RATIO))
    return [
        [
            Region(
                group.x + place % group.beside * layout.along,
                2 * (group.y + 1 + place // group.beside * layout.down),
                layout.columns,
                halves,
            )
            for place in range(ceil(count / layout.each))
        ]
        for group, count in zip(layout.groups, _pages_of_groups(layout, pages), strict=True)
    ]


def _assert_nothing_touches(layout: GridLayout, pages: tuple[int, ...]) -> None:
    whole = Region(0, 0, layout.size.width, 2 * layout.size.height)
    areas = []
    for places, group in zip(_places(layout, pages), layout.groups, strict=True):
        words = Region(group.x, 2 * group.y, group.width, 2)
        for one, other in combinations((words, *places[:80]), 2):
            assert not one.overlaps(other)
        area = Region.from_union([words, *places])
        assert whole.contains_region(area)
        areas.append(area)
    assert not any(one.overlaps(other) for one, other in combinations(areas, 2))


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
@pytest.mark.parametrize("pages", PLANS.values(), ids=PLANS)
def test_every_page_has_its_place_in_every_window(
    pages: tuple[int, ...], room: tuple[int, int]
) -> None:
    layout = _layout(pages, room)
    assert layout.size.width <= room[0] and layout.size.height <= room[1]
    assert len(layout.groups) == len(pages)
    _assert_nothing_touches(layout, pages)
    grid_layout.cache_clear()
    assert _layout(pages, room) == layout


@pytest.mark.parametrize("sheets", [60, 255])
def test_as_many_sheets_as_a_backup_can_have_fit_into_the_smallest_window(sheets: int) -> None:
    pages = (9, 32, 2, *(1,) * sheets)
    layout = _layout(pages, SMALL_ROOM)
    assert layout.size.width <= SMALL_ROOM[0]
    assert layout.size.height <= SMALL_ROOM[1]
    # Only the sheets come together, and all of them have a place.
    assert layout.pdfs == (1, 1, 1, sheets)
    _assert_nothing_touches(layout, pages)


def test_only_pdfs_of_one_kind_come_together() -> None:
    kinds = ("backup", "inventory", *("sheet",) * 200, *("signing_sheet",) * 100)
    pages = (1,) * len(kinds)
    layout = grid_layout(pages, (9,) * len(pages), RATIO, *SMALL_ROOM, kinds)
    assert layout.pdfs == (1, 1, 200, 100)
    assert layout.size.width <= SMALL_ROOM[0] and layout.size.height <= SMALL_ROOM[1]


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
def test_sheets_have_their_own_names_as_long_as_all_fit(room: tuple[int, int]) -> None:
    assert set(_layout((9, 32, 2, *(1,) * 16), room).pdfs) == {1}


@pytest.mark.parametrize("room", ROOMS, ids=size_id)
@pytest.mark.parametrize(
    "pages",
    [(1,), (9, 32, 2, 1, 1, 1), (1,) * 16, (40,)],
    ids=["one page", "usual", "16 shards", "40 pages"],
)
def test_pages_share_a_place_only_when_there_are_very_many(
    pages: tuple[int, ...], room: tuple[int, int]
) -> None:
    assert _layout(pages, room).each == 1


def test_more_room_never_makes_the_pages_smaller() -> None:
    for pages in PLANS.values():
        columns = [_layout(pages, (width, width // 2)).columns for width in range(64, 250, 6)]
        assert columns == sorted(columns)


@run_settings(max_examples=60, deadline=None)
@given(
    pages=st.lists(st.integers(1, 90), min_size=1, max_size=12).map(tuple),
    width=st.integers(1, 250),
    height=st.integers(1, 90),
)
def test_no_two_places_touch_whatever_the_room(
    pages: tuple[int, ...], width: int, height: int
) -> None:
    layout = _layout(pages, (width, height))
    _assert_nothing_touches(layout, pages)
    if width >= SMALL_ROOM[0] and height >= SMALL_ROOM[1]:
        assert layout.size.width <= width and layout.size.height <= height


# The pages on the screen


def _pdf(
    drawn: int = 0, checked: int = 0, state: PaperState = "checking", pages: int = 9
) -> PdfPlaces:
    return PdfPlaces(pile("backup", pages, state), drawn, checked)


SHEET = PdfPlaces(pile("sheet", 1, "empty", 1))


def _corners(grid: PageGrid, room: tuple[int, int]) -> list[list[str]]:
    """The colour that each place has in its corner, where every page is bare paper."""

    cells = draw(grid, room)
    pages = tuple(pdf.pile.document.pages or 1 for pdf in grid.pdfs)
    words = tuple(2 + len(pdf.pile.short_label) for pdf in grid.pdfs)
    kinds = tuple(pdf.pile.document.kind for pdf in grid.pdfs)
    layout = grid_layout(pages, words, RATIO, *room, kinds)
    left = (room[0] - layout.size.width) // 2
    top = (room[1] - layout.size.height) // 2
    return [
        [cells[top + place.y // 2][left + place.x].upper for place in places]
        for places in _places(layout, pages)
    ]


def _with_grid(
    look: Callable[[PageGrid, HeldClock, OpenStand], Awaitable[None]], *, animations: bool = True
) -> None:
    async def run() -> None:
        clock = HeldClock()
        grid = PageGrid(clock)
        async with on_screen(grid, animations=animations) as opened:
            await look(grid, clock, opened)

    asyncio.run(run())


@pytest.mark.parametrize("room", EVERY_ROOM, ids=size_id)
def test_a_page_is_dark_then_grey_when_drawn_and_white_when_checked(room: tuple[int, int]) -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        dark = hex_of(grid.wall_look().empty)
        grid.pdfs = (_pdf(state="preparing"), SHEET)
        assert _corners(grid, room) == [[dark] * 9, [dark]]

        grid.pdfs = (_pdf(drawn=4, state="preparing"), SHEET)
        clock.now += LONG
        pages, sheet = _corners(grid, room)
        grey = pages[0]
        assert brightness(dark) < brightness(grey) < brightness(PAPER) / 2
        assert (pages, sheet) == ([grey] * 4 + [dark] * 5, [dark])

        grid.pdfs = (_pdf(drawn=9, checked=3), SHEET)
        assert _corners(grid, room) == [[grey] * 9, [dark]]
        clock.now += LONG
        # However long it takes, no page turns white that was not read back.
        assert _corners(grid, room) == [[PAPER] * 3 + [grey] * 6, [dark]]
        clock.now += 1000 * LONG
        assert _corners(grid, room) == [[PAPER] * 3 + [grey] * 6, [dark]]

    _with_grid(look)


def test_the_white_eases_in_and_only_ever_grows() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9),)
        grey = _corners(grid, USUAL_ROOM)[0][0]
        grid.pdfs = (_pdf(drawn=9, checked=1),)
        seen = [_corners(grid, USUAL_ROOM)[0][0]]
        while grid.is_moving():
            clock.now += 0.05
            seen.append(_corners(grid, USUAL_ROOM)[0][0])
        levels = [brightness(colour) for colour in seen]
        assert seen[0] == grey and seen[-1] == PAPER
        assert levels == sorted(levels) and len(set(levels)) > 3

        # One more page does not begin the first one again.
        grid.pdfs = (_pdf(drawn=9, checked=2),)
        assert _corners(grid, USUAL_ROOM)[0][:3] == [PAPER, grey, grey]

    _with_grid(look)


@pytest.mark.parametrize("animations", [True, False])
def test_nothing_moves_once_the_white_is_there(animations: bool) -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        assert not grid.is_moving()
        grid.pdfs = (_pdf(drawn=9),)
        assert not grid.is_moving()
        grid.pdfs = (_pdf(drawn=9, checked=9),)
        clock.now += LONG
        assert not grid.is_moving()

    _with_grid(look, animations=animations)


def test_without_animations_a_checked_page_is_white_at_once() -> None:
    async def look(grid: PageGrid, _: HeldClock, opened: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=5),)
        corners = _corners(grid, USUAL_ROOM)[0]
        assert corners[:5] == [PAPER] * 5
        assert PAPER not in corners[5:]

    _with_grid(look, animations=False)


def test_a_new_run_begins_dark_and_eases_again() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=9, state="checked"),)
        clock.now += LONG
        assert _corners(grid, USUAL_ROOM) == [[PAPER] * 9]
        assert grid.all_checked_since == clock.now - LONG

        grid.pdfs = (_pdf(state="empty"),)
        assert _corners(grid, USUAL_ROOM) == [[hex_of(grid.wall_look().empty)] * 9]
        assert grid.all_checked_since is None
        grid.pdfs = (_pdf(drawn=9, checked=9, state="checked"),)
        assert PAPER not in _corners(grid, USUAL_ROOM)[0]
        assert grid.all_checked_since == clock.now

    _with_grid(look)


def test_white_pages_stay_white_when_a_later_pdf_has_more_pages_than_were_counted() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        done = _pdf(drawn=9, checked=9, state="checked")
        grid.pdfs = (done, PdfPlaces(pile("guide", 4, "preparing")))
        clock.now += LONG
        assert _corners(grid, USUAL_ROOM)[0] == [PAPER] * 9
        grid.pdfs = (done, PdfPlaces(pile("guide", 5, "preparing"), drawn=1))
        assert _corners(grid, USUAL_ROOM)[0] == [PAPER] * 9

    _with_grid(look)


def test_only_the_pdf_that_has_another_number_of_pages_begins_again() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        done = _pdf(drawn=9, checked=9, state="checked")
        grid.pdfs = (done, PdfPlaces(pile("guide", 4, "checking"), 4, 2))
        clock.now += LONG
        grid.pdfs = (done, PdfPlaces(pile("guide", 5, "checking"), 5, 2))
        backup, guide = _corners(grid, USUAL_ROOM)
        assert backup == [PAPER] * 9
        assert PAPER not in guide and len(set(guide)) == 1

    _with_grid(look)


def _many_sheets(count: int, checked: int, *, stopping: bool = False) -> tuple[PdfPlaces, ...]:
    """So many sheets that they are one group. One more than ``checked`` is drawn."""

    def sheet(number: int) -> PdfPlaces:
        done: PaperState = "given up" if stopping else "checked"
        now: PaperState = "empty" if stopping else "checking"
        state = done if number <= checked else now if number == checked + 1 else "empty"
        return PdfPlaces(
            pile("sheet", 1, state, number), int(number <= checked + 1), int(number <= checked)
        )

    return tuple(sheet(number) for number in range(1, count + 1))


@pytest.mark.parametrize("room", [SMALL_ROOM, USUAL_ROOM], ids=size_id)
@pytest.mark.parametrize("checked", [0, 1, 99, 200])
def test_each_of_very_many_sheets_has_a_place_of_its_own(
    checked: int, room: tuple[int, int]
) -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = _many_sheets(200, checked)
        clock.now += LONG
        cells = draw(grid, room)
        dark = hex_of(grid.wall_look().empty)
        looks = [
            "white" if colour == PAPER else "dark" if colour == dark else "grey"
            for [*places] in _corners(grid, room)
            for colour in places
        ]
        waiting = 200 - checked
        assert looks == ["white"] * checked + (["grey"] + ["dark"] * waiting)[:waiting]
        count = f"{checked} of 200" if waiting else "200 pages"
        assert _words(cells) == f"{'■' if waiting else '✓'} Shards {count}"

    _with_grid(look)


def test_very_many_sheets_are_only_as_far_as_the_run() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        # The run says that sheet 5 was checked, but not yet that sheet 3 was.
        sheets = [PdfPlaces(pile("sheet", 1, "empty", number)) for number in range(1, 201)]
        for index in (0, 1, 4):
            sheets[index] = replace(sheets[index], drawn=1, checked=1)
        grid.pdfs = tuple(sheets)
        clock.now += LONG
        assert "2 of 200" not in _words(draw(grid, SMALL_ROOM))
        looks = [colour for places in _corners(grid, SMALL_ROOM) for colour in places]
        assert len(set(looks[:2])) == len(set(looks[2:])) == 1
        assert looks[0] != looks[2] == hex_of(grid.wall_look().empty)

    _with_grid(look)


def test_very_many_sheets_that_are_given_up_have_no_tick() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = _many_sheets(200, 50, stopping=True)
        clock.now += LONG
        colours = grid.wall_look()
        assert _signs(draw(grid, SMALL_ROOM)) == [("■", hex_of(colours.empty_label))]
        assert PAPER not in _corners(grid, SMALL_ROOM)[0]

    _with_grid(look)


def test_the_pages_of_a_pdf_that_the_run_stopped_at_fade_too() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = (_pdf(9, 9, "given up"), _pdf(9, 3, "given up"))
        clock.now += LONG
        done, stopped = _corners(grid, LARGE_ROOM)
        assert stopped[:3] == done[:3]
        assert PAPER not in stopped
        assert [sign for sign, _ in _signs(draw(grid, LARGE_ROOM))] == ["✓", "■"]

    _with_grid(look)


def test_all_are_checked_only_when_the_last_page_is() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        assert grid.all_checked_since is None
        done = _pdf(drawn=9, checked=9, state="checked")
        grid.pdfs = (done, SHEET)
        clock.now += LONG
        assert grid.all_checked_since is None
        grid.pdfs = (done, replace(SHEET, drawn=1))
        assert grid.all_checked_since is None
        grid.pdfs = (done, replace(SHEET, drawn=1, checked=1))
        assert grid.all_checked_since == clock.now

    _with_grid(look)


def test_a_place_of_several_pages_waits_for_the_last_of_them() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        each = grid_layout((600,), (8,), RATIO, *SMALL_ROOM).each
        assert each > 1
        dark = hex_of(grid.wall_look().empty)
        grid.pdfs = (_pdf(drawn=each - 1, pages=600),)
        assert set(_corners(grid, SMALL_ROOM)[0]) == {dark}
        grid.pdfs = (_pdf(drawn=600, checked=2 * each - 1, pages=600),)
        clock.now += LONG
        first, *others = _corners(grid, SMALL_ROOM)[0]
        assert first == PAPER and PAPER not in others and dark not in others
        grid.pdfs = (_pdf(drawn=600, checked=600, pages=600),)
        clock.now += LONG
        assert set(_corners(grid, SMALL_ROOM)[0]) == {PAPER}

    _with_grid(look)


def test_pages_that_are_given_up_fade_and_promise_nothing() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=9, state="given up"), SHEET)
        clock.now += LONG
        colours = grid.wall_look()
        faded = set(_corners(grid, USUAL_ROOM)[0])
        assert len(faded) == 1
        assert brightness(hex_of(colours.empty)) < brightness(faded.pop()) < brightness(PAPER)
        assert _signs(draw(grid, USUAL_ROOM)) == [
            ("✓", hex_of(colours.empty_label)),
            ("■", hex_of(colours.empty_label)),
        ]

    _with_grid(look)


def _signs(cells: Cells) -> list[tuple[str, str]]:
    return [
        (cell.letter, cell.ink)
        for line in cells
        for cell in line
        if cell.letter in "■✓×" and cell.letter
    ]


def test_only_a_pdf_that_was_checked_has_a_tick() -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        for state in get_args(PaperState):
            grid.pdfs = (_pdf(drawn=9, checked=9, state=state),)
            clock.now += LONG
            [(sign, ink)] = _signs(draw(grid, USUAL_ROOM))
            assert (sign == "✓") == (state in ("checked", "given up")), state
            assert (ink == hex_of(grid.wall_look().checked)) == (state == "checked"), state

    _with_grid(look)


def _words(cells: Cells) -> str:
    return " ".join(words_of(cells).split())


def test_the_words_count_the_pages_only_while_they_are_checked() -> None:
    async def look(grid: PageGrid, _: HeldClock, opened: OpenStand) -> None:
        words = {}
        for state in ("empty", "preparing", "checking", "checked", "given up"):
            grid.pdfs = (_pdf(drawn=9, checked=3, state=state), SHEET)
            words[state] = _words(draw(grid, USUAL_ROOM))
        assert words == {
            "empty": "■ Backup 9 pages ■ Shard 1",
            "preparing": "■ Backup 9 pages ■ Shard 1",
            "checking": "■ Backup 3 of 9 ■ Shard 1",
            "checked": "✓ Backup 9 pages ■ Shard 1",
            # Only 3 of them were read back when the run was stopped, so there is no tick.
            "given up": "■ Backup 9 pages ■ Shard 1",
        }

    _with_grid(look)


def test_the_name_of_the_pdf_that_is_made_now_is_bold() -> None:
    async def look(grid: PageGrid, _: HeldClock, opened: OpenStand) -> None:
        for state in get_args(PaperState):
            grid.pdfs = (_pdf(drawn=9, state=state), SHEET)
            bold = "".join(
                cell.letter for line in draw(grid, USUAL_ROOM) for cell in line if cell.bold
            )
            assert bold == ("Backup" if state in ("checking", "preparing") else ""), state

    _with_grid(look)


def test_a_narrow_pdf_has_its_short_name_and_a_wide_one_the_whole() -> None:
    async def look(grid: PageGrid, _: HeldClock, opened: OpenStand) -> None:
        grid.pdfs = (PdfPlaces(pile("guide", 2, "empty")), SHEET)
        assert "Recovery guide" in words_of(draw(grid, LARGE_ROOM))
        # In little room the words are cut nowhere: the short name is there, whole.
        narrow = words_of(draw(grid, (24, 8)))
        assert "Guide" in narrow and "Recovery" not in narrow

    _with_grid(look)


@pytest.mark.parametrize("pages", PLANS.values(), ids=PLANS)
def test_the_picture_fills_exactly_its_room(pages: tuple[int, ...]) -> None:
    async def look(grid: PageGrid, clock: HeldClock, _: OpenStand) -> None:
        grid.pdfs = tuple(_pdf(count, count // 2, pages=count) for count in pages)
        for room in (*ROOMS, *TINY):
            draw(grid, room)

    _with_grid(look)


def test_without_pdfs_nothing_is_drawn() -> None:
    async def look(grid: PageGrid, _: HeldClock, opened: OpenStand) -> None:
        cells = draw(grid, USUAL_ROOM)
        ground = hex_of(grid.wall_look().page.ground)
        assert {(cell.upper, cell.lower, cell.letter) for line in cells for cell in line} == {
            (ground, ground, " ")
        }
        assert not grid.is_moving()

    _with_grid(look)


def _halves(cells: Cells) -> list[list[str]]:
    return [
        [cell.lower if is_lower else cell.upper for cell in line]
        for line in cells
        for is_lower in (False, True)
    ]


def _whites_on_screen(grid: PageGrid) -> int:
    """Half cells of white paper in the lines that Textual was given last."""

    return sum(row.count(PAPER) for row in drawing(grid).halves)


def test_the_screen_shows_what_is_drawn_and_steps_on() -> None:
    async def look(grid: PageGrid, clock: HeldClock, opened: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=9),)
        await opened.desk.until(lambda: "9 of 9" in opened.desk.text, "the words of the PDF")
        assert drawing(grid).letters == [text_of(line) for line in draw(grid, grid.size)]
        assert _whites_on_screen(grid) == 0
        while grid.is_moving():
            clock.now += 0.05
            grid.step_on()
            await opened.pilot.pause()
        assert drawing(grid).halves == _halves(draw(grid, grid.size))
        assert _whites_on_screen(grid) > 0

    _with_grid(look)


def test_a_late_step_still_brings_the_white_to_its_end() -> None:
    async def look(grid: PageGrid, clock: HeldClock, opened: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=9),)
        clock.now += 0.15
        grid.step_on()
        await opened.pilot.pause()
        assert _whites_on_screen(grid) == 0
        # The machine was busy, and the next step comes a little late.
        clock.now += 0.5
        grid.step_on()
        await opened.pilot.pause()
        assert _whites_on_screen(grid) > 0

    _with_grid(look)


def test_a_draw_for_the_sake_of_a_neighbour_is_not_taken_for_the_last_one() -> None:
    async def look(grid: PageGrid, clock: HeldClock, opened: OpenStand) -> None:
        grid.pdfs = (_pdf(drawn=9, checked=9),)
        clock.now += 0.15
        grid.step_on()
        await opened.pilot.pause()
        clock.now += 0.5
        # Textual draws a picture also when only its neighbours change, and shows nothing of it.
        grid.render_lines(Region(0, 0, 0, 0))
        with patch.object(grid, "refresh", wraps=grid.refresh) as asked:
            grid.step_on()
            grid.step_on()
        asked.assert_called_once_with()

    _with_grid(look)
