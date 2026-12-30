"""The pages of all documents on the last look and during a run, read from the lines they draw."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from functools import cache
from typing import get_args

import pytest
from textual.color import Color
from textual.containers import Container, VerticalScroll

from ethernity.app.desk.pictures.page import Document
from ethernity.app.desk.pictures.wall import PageWall, PaperState, Pile
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.jobs.shared.documents import DocumentKind
from tests.support.cells import PAGE, Drawing, drawing, stand
from tests.support.samples import size_id

ORANGE, PAPER, INK = "#f2a20d", "#fbf6ef", "#0b1a26"
# The room beside the last look in the usual and in a large window.
USUAL, LARGE = (68, 31), (106, 40)
NAMES: dict[DocumentKind, tuple[str, str]] = {
    "backup": ("Backup", "Backup"),
    "guide": ("Recovery guide", "Guide"),
    "inventory": ("Inventory", "Inventory"),
    "sheet": ("Shard", "Shard"),
    "signing_sheet": ("Signing-key shard", "Key"),
    "kit": ("Recovery kit", "Kit"),
}


def _pile(document: DocumentPages, state: PaperState = "inked") -> Pile:
    number = f" {document.number}" if document.number else ""
    label, short_label = (name + number for name in NAMES[document.kind])
    return Pile(
        document=Document(
            kind=document.kind, page=PAGE, name=short_label.upper(), pages=document.pages
        ),
        label=label,
        short_label=short_label,
        state=state,
    )


def _plan(sheets: int = 3, key_sheets: int = 0) -> PagePlan:
    """The PDFs of a usual backup, about 73 pages, in the order in which they are made."""
    return PagePlan(
        documents=(
            DocumentPages(kind="backup", pages=14),
            DocumentPages(kind="guide", pages=54),
            DocumentPages(kind="inventory", pages=2),
            *(
                DocumentPages(kind=kind, pages=1, number=number, total=total)
                for kind, total in (("sheet", sheets), ("signing_sheet", key_sheets))
                for number in range(1, total + 1)
            ),
        ),
        exact=False,
    )


def _piles(plan: PagePlan, *states: PaperState) -> tuple[Pile, ...]:
    rest: list[PaperState] = ["inked"] * (len(plan.documents) - len(states))
    return tuple(map(_pile, plan.documents, [*states, *rest]))


@cache
def _drawn(
    piles: tuple[Pile, ...],
    room: tuple[int, int] = USUAL,
    theme: str = "",
    *,
    planned: bool = False,
) -> Drawing:
    async def run() -> Drawing:
        wall = PageWall()
        wall.piles, wall.planned = piles, planned
        holder = VerticalScroll(wall)
        holder.styles.width, holder.styles.height = room
        size = (max(room[0], 116), max(room[1] + 1, 34))
        async with stand(holder, size=size) as opened:
            if theme:
                opened.desk.app.theme = theme
                await opened.pilot.pause()
            return drawing(wall)

    return asyncio.run(run())


def _labels(picture: Drawing) -> list[str]:
    """The words below the papers, from left to right and from top to bottom."""
    text = "  ".join(line for line in picture.letters if "■" in line)
    return [" ".join(part.split()) for part in text.split("■")[1:]]


@pytest.mark.parametrize("room", [USUAL, LARGE], ids=size_id)
def test_about_73_pages_fit_without_scrolling(room: tuple[int, int]) -> None:
    picture = _drawn(_piles(_plan()), room)
    # One line stays free above and below.
    assert len(picture.letters) == room[1] - 2
    assert {len(line) for line in picture.letters} == {room[0]}
    guide = "Guide" if room == USUAL else "Recovery guide"
    assert _labels(picture) == [
        "Backup 14 pages",
        f"{guide} 54 pages",
        "Inventory 2 pages",
        "Shard 1",
        "Shard 2",
        "Shard 3",
    ]


def test_the_piles_stand_in_the_order_in_which_the_pdfs_are_made() -> None:
    labels = _labels(_drawn(_piles(_plan(sheets=2, key_sheets=2)), LARGE))
    kinds = ["Backup", "Recovery guide", "Inventory", "Shard 1", "Shard 2"]
    kinds += ["Signing-key shard 1", "Signing-key shard 2"]
    assert len(labels) == len(kinds)
    assert all(label.startswith(kind) for label, kind in zip(labels, kinds, strict=True))


def test_many_sheets_make_the_wall_higher_instead_of_leaving_some_out() -> None:
    picture = _drawn(_piles(_plan(sheets=20, key_sheets=20)))
    assert len(picture.letters) > USUAL[1]
    assert [label for label in _labels(picture) if label.startswith("Shard")] == [
        f"Shard {number}" for number in range(1, 21)
    ]
    assert len(_labels(picture)) == 43


def _papers(picture: Drawing) -> list[tuple[int, int]]:
    """How wide and high the papers in the upper row are. Papers never touch each other."""
    top = next(row for row in picture.halves if PAPER in row)
    widths = "".join("#" if colour == PAPER else " " for colour in top).split()
    columns = [list(column) for column in zip(*picture.halves, strict=True)]
    first = next(column for column in columns if PAPER in column)
    height = len("".join("#" if colour == PAPER else " " for colour in first).split()[0])
    return [(len(width), height) for width in widths]


@pytest.mark.parametrize(("width_mm", "height_mm"), [(210, 297), (216, 279), (148, 210)])
def test_the_papers_have_the_proportions_of_the_real_ones(
    width_mm: float, height_mm: float
) -> None:
    page = replace(PAGE, width_mm=width_mm, height_mm=height_mm)
    piles = (replace(p, document=replace(p.document, page=page)) for p in _piles(_plan()))
    for width, height in _papers(_drawn(tuple(piles))):
        assert abs(height - width * height_mm / width_mm) <= 1.01


def test_a_pile_with_more_pages_is_thicker() -> None:
    """In a large window all pages can be seen: two in each column, the first one in front."""
    lines = _drawn(_piles(_plan()), LARGE).letters
    edges = {tuple(len(run) for run in re.findall("▌+", line)) for line in lines if "▌" in line}
    assert edges == {(7, 27), (1,)}


@pytest.mark.parametrize("state", ["empty", "preparing"])
def test_a_thick_pile_that_waits_is_evenly_dark(state: PaperState) -> None:
    guide = _pile(DocumentPages(kind="guide", pages=54), state)
    picture = _drawn((guide,), LARGE)
    edge = [
        (upper, line)
        for upper, line in zip(picture.halves[::2], picture.letters, strict=True)
        if "▌" in line
    ]
    row, line = edge[len(edge) // 2]
    behind = [colour for colour, letter in zip(row, line, strict=True) if letter == "▌"]
    assert len(behind) == 27
    # The last column has only one of the 53 pages behind the first one.
    assert len(set(behind[:-1])) == 1


def test_a_pile_that_is_not_counted_has_no_number() -> None:
    counting = _pile(DocumentPages(kind="backup", pages=None))
    assert _labels(_drawn((counting,))) == ["Backup"]


def test_only_a_page_with_a_band_shows_one() -> None:
    pile = _piles(_plan())[0]
    page = replace(PAGE, band=ORANGE)
    with_band = replace(pile, document=replace(pile.document, page=page))
    assert ORANGE in _drawn((with_band,)).colours()
    assert ORANGE not in _drawn((pile,)).colours()


def _drawn_in_each_state() -> dict[PaperState, Drawing]:
    """The pile of the backup in all of its states, drawn in one app."""

    async def run() -> dict[PaperState, Drawing]:
        walls: dict[PaperState, PageWall] = {state: PageWall() for state in get_args(PaperState)}
        holders = []
        for state, wall in walls.items():
            wall.piles = _piles(_plan(sheets=0), state)[:1]
            holders.append(holder := VerticalScroll(wall))
            holder.styles.width, holder.styles.height = USUAL
            holder.styles.position = "absolute"
        async with stand(Container(*holders)):
            return {state: drawing(wall) for state, wall in walls.items()}

    return asyncio.run(run())


def _look(picture: Drawing) -> tuple[str, str]:
    """What is on the paper, and the mark in front of its name."""
    (label,) = [line for line in picture.letters if "Backup" in line]
    text = "".join(picture.letters)
    if "MAIN DOCUMENT" not in text:
        printed = "an outline" if "╭" in text and "╯" in text else "nothing"
    else:
        printed = "the page" if PAPER in picture.colours() else "the page, dim"
    return printed, label.split()[0]


def test_each_state_has_its_own_look() -> None:
    assert {state: _look(picture) for state, picture in _drawn_in_each_state().items()} == {
        "empty": ("nothing", "■"),
        "preparing": ("nothing", "■"),
        "checking": ("the page", "■"),
        "inked": ("the page", "■"),
        "checked": ("the page", "✓"),
        "failed": ("the page", "×"),
        "given up": ("the page, dim", "✓"),
        "unsaved": ("the page, dim", "■"),
        "unmade": ("an outline", "■"),
    }


@pytest.mark.parametrize("state", ["inked", "checked"])
def test_the_paper_that_holds_the_passphrase_has_a_warning(state: PaperState) -> None:
    pile = _piles(_plan(), "inked", state)[1]
    pile = replace(pile, document=replace(pile.document, holds_passphrase=True))
    assert any("! Recovery guide" in line for line in _drawn((pile,)).letters)


def _bold_words(piles: tuple[Pile, ...]) -> str:
    async def run() -> str:
        wall = PageWall()
        wall.piles = piles
        async with stand(VerticalScroll(wall)):
            lines = [wall.render_line(y) for y in range(wall.size.height)]
        labels = [line for line in lines if "■" in line.text]
        return "".join(
            text for line in labels for text, style, _ in line if style is not None and style.bold
        )

    return asyncio.run(run())


def test_the_pdf_that_is_being_prepared_has_a_bold_name_and_no_bar() -> None:
    piles = _piles(_plan(), "checked", "preparing", *["empty"] * 4)
    assert _bold_words(piles) == "Recovery guide"
    assert not any("━" in line for line in _drawn(piles).letters)


def test_the_pdf_that_is_being_checked_has_a_bar_across_its_pile_and_a_bold_name() -> None:
    piles = _piles(_plan(), "checked", "checking", *["empty"] * 4)
    bars = [line for line in _drawn(piles, LARGE).letters if "━" in line]
    assert len(bars) == 1
    # It crosses the paper and all pages behind it, but no other pile.
    assert re.fullmatch(r" *[^━]*━{50} *", bars[0])
    assert _bold_words(piles) == "Recovery guide"
    assert not any("━" in line for line in _drawn(_piles(_plan(), "checked"), LARGE).letters)


def test_red_bars_stand_on_both_sides_of_the_pile_that_failed() -> None:
    piles = _piles(_plan(), "unsaved", "failed", *["unmade"] * 4)
    lines = [line for line in _drawn(piles, LARGE).letters if "▐" in line]
    # A bar for each line of the paper: 23 columns are 16 lines, or a little more.
    assert len(lines) >= 16
    for line in lines:
        pile = line[line.index("▐") + 1 :]
        assert pile.rstrip().endswith("▌▌")
    assert not any("▐" in line for line in _drawn(_piles(_plan(), "checked"), LARGE).letters)


@pytest.mark.parametrize(
    ("planned", "number"), [(False, "PAGE 1 / 14"), (True, "PAGE 1 / about 14")]
)
def test_papers_with_room_say_their_page_number(planned: bool, number: str) -> None:
    text = "\n".join(_drawn(_piles(_plan()), LARGE, planned=planned).letters)
    assert number in text
    # A sheet is one page, and nobody has to guess that.
    assert len(re.findall(r"PAGE 1 / 1\b", text)) == 3
    assert "PAGE" not in "\n".join(_drawn(_piles(_plan()), USUAL, planned=planned).letters)


def test_the_colours_of_the_states_come_from_the_theme() -> None:
    async def run() -> None:
        wall = PageWall()
        wall.piles = _piles(_plan(), "checked", "failed", "empty")
        async with stand(VerticalScroll(wall)) as opened:
            colours = opened.desk.app.get_css_variables()
            shown = opened.desk.colours
            for name in ("success", "error", "doc-sheet", "raised-quiet"):
                assert colours[name].lower() in shown
            wall.piles = _piles(_plan(), *["checked"] * 6)
            await opened.desk.until(lambda: opened.desk.text.count("✓") == 6, "a tick for each PDF")
            assert colours["error"].lower() not in opened.desk.colours
            wall.piles = _piles(_plan(), "preparing", *["given up"] * 5)
            await opened.desk.until(lambda: opened.desk.text.count("■") == 1, "the square")
            assert colours["doc-backup"].lower() in opened.desk.colours
            # The tick stays, but it promises nothing.
            assert colours["success"].lower() not in opened.desk.colours

    asyncio.run(run())


def test_the_look_of_a_wall_has_the_colours_of_the_theme_that_is_on() -> None:
    names = {
        "empty": "raised-quiet",
        "empty_behind": "line",
        "label": "muted",
        "empty_label": "dim",
        "making_label": "foreground",
        "making": "accent",
        "checked": "success",
        "failed": "error",
        "warning": "warning",
    }
    kinds: dict[DocumentKind, str] = {
        "backup": "doc-backup",
        "guide": "doc-guide",
        "inventory": "doc-inventory",
        "sheet": "doc-sheet",
        "signing_sheet": "doc-key",
        "kit": "doc-key",
    }

    async def run() -> None:
        wall = PageWall()
        async with stand(VerticalScroll(wall)) as opened:
            app = opened.desk.app
            looks = []
            for theme in ("ethernity-desk", "textual-light"):
                app.theme = theme
                await opened.pilot.pause()
                look, colours = wall.wall_look(), app.get_css_variables()
                assert look.page.ground == wall.background_colors[1]
                assert (look.page.paper, look.page.ink, look.page.shadow) == tuple(
                    Color.parse(colours[name]) for name in ("paper", "ink", "dim")
                )
                for part, name in names.items():
                    assert getattr(look, part) == Color.parse(colours[name]), part
                for kind, name in kinds.items():
                    assert look.of_kind(kind) == Color.parse(colours[name]), kind
                looks.append(look)
            assert looks[0] != looks[1]

    asyncio.run(run())


def test_without_piles_nothing_is_drawn() -> None:
    assert len(_drawn(()).colours()) == 1
