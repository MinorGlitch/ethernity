"""What the desk draws can be seen in every theme that comes with the app."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import pytest
from textual.color import Color
from textual.containers import Container, VerticalScroll

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.look import contrast, theme_of
from ethernity.app.desk.pictures import PageView, PageWall, PaperState
from ethernity.app.desk.press import KeyTestPicture
from ethernity.app.desk.ways import Way, WayList
from ethernity.tasks import palettes
from tests.support.desk import Desk, drawing, open_desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_replace import open_replace
from tests.support.desk_sampler import stand
from tests.support.press_drawing import SMALL, USUAL, cells_of, draw, hex_of, key_test, pile

READY_MADE = [name for name in palettes.names() if name not in (palettes.USUAL, palettes.TERMINAL)]
EVERY_LOOK = [palettes.USUAL, *READY_MADE]


async def _wear(desk: Desk, name: str) -> None:
    """Take this theme while the desk is open, as Settings does."""

    if name != palettes.USUAL:
        # With a name of its own, so that the app sees another theme each time.
        theme = replace(theme_of(palettes.find(name, Path("unused"))), name=name)
        desk.app.register_theme(theme)
        desk.app.theme = name
    await desk.settle()


def _contrast(one: str, other: str) -> float:
    return contrast(Color.parse(one), Color.parse(other))


def _faint(halves: Iterable[str], ground: str) -> dict[str, float]:
    """The larger parts of a drawing that can hardly be told from what is behind them."""

    return {
        colour: round(found, 2)
        for colour, size in Counter(halves).items()
        if size >= 40 and colour != ground and (found := _contrast(colour, ground)) < 1.3
    }


# The pictures


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_paper_that_waits_can_be_seen(name: str) -> None:
    picture = KeyTestPicture()
    # Three sheets with room for their print, and sixteen small cards.
    tests = [(USUAL, key_test(0)), (SMALL, key_test(0, sheets=16, needed=8))]

    async with stand(Container(picture)) as opened:
        await _wear(opened.desk, name)
        ground = hex_of(picture.wall_look().page.ground)
        for size, facts in tests:
            picture.facts = facts
            cells = draw(picture, size)
            halves = [half for line in cells for cell in line for half in (cell.upper, cell.lower)]
            assert _faint(halves, ground) == {}


@pytest.mark.parametrize("name", EVERY_LOOK)
@pytest.mark.parametrize("state", ["given up", "unsaved"])
@on_the_desk
async def test_paper_that_is_not_kept_can_be_seen(name: str, state: PaperState) -> None:
    wall = PageWall()
    wall.piles = tuple(pile("sheet", state=state, number=number) for number in (1, 2, 3))

    async with stand(VerticalScroll(wall)) as opened:
        await _wear(opened.desk, name)
        halves = [half for line in drawing(wall).halves for half in line]
        assert _faint(halves, hex_of(wall.wall_look().page.ground)) == {}


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_the_place_of_the_passphrase_can_be_read(name: str) -> None:
    view, wall = PageView(), PageWall()
    view.document = replace(pile("guide").document, holds_passphrase=True)
    view.styles.width, view.styles.height = 52, 26

    async with stand(Container(view), VerticalScroll(wall)) as opened:
        await _wear(opened.desk, name)
        lines = cells_of(view.render_line(y) for y in range(view.size.height))
        (words,) = (line for line in lines if "PASSPHRASE" in "".join(cell.letter for cell in line))
        inks = {(cell.ink, cell.lower) for cell in words if cell.letter in "PASHRE"}
        (own,) = inks
        assert _contrast(*own) >= 4.5

        # The piles and the pages of a run have the same place, with the same two colours.
        look = wall.wall_look().passphrase
        assert (hex_of(look.ink), hex_of(look.ground)) == own


# The spare sheets, which are paler than the others


def _spare(desk: Desk) -> tuple[str, str]:
    """The colour of a spare sheet on screen, and the one behind it."""

    screen = desk.app.screen
    card = screen.query(".card.-spare").first()
    assert card.is_on_screen
    x, y = card.region.offset
    colours = [screen.get_style_at(*place).bgcolor for place in ((x, y), (x - 1, y))]
    assert colours[0] is not None and colours[1] is not None
    paper, behind = (colour.get_truecolor().hex for colour in colours if colour is not None)
    return paper, behind


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_a_spare_sheet_of_a_new_backup_can_be_seen(tmp_path: Path, name: str) -> None:
    (tmp_path / "will.txt").write_text("the house goes to Ada")
    async with open_desk(DeskApp()) as desk:
        desk.tasks.backup.mark(tmp_path / "will.txt")
        await _wear(desk, name)
        await desk.open_new_backup()
        await desk.settle()
        assert _contrast(*_spare(desk)) >= 1.3


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_a_spare_sheet_to_replace_can_be_seen(tmp_path: Path, name: str) -> None:
    async with open_replace(tmp_path) as replacing:
        await _wear(replacing.desk, name)
        assert _contrast(*_spare(replacing.desk)) >= 1.3


# Words


@on_the_desk
async def test_a_list_of_ways_takes_the_colours_of_another_theme() -> None:
    ways = WayList()

    async with stand(ways) as opened:
        desk = opened.desk
        ways.ways = (Way("open_files", "Open the files"), Way("add_sheets", "Add sheets"))
        await desk.settle()
        await desk.press("tab", "down")
        for name in (*READY_MADE, palettes.USUAL):
            if name == palettes.USUAL:
                desk.app.theme = "ethernity-desk"
                await desk.settle()
            else:
                await _wear(desk, name)
            key = ways.get_visual_style("way-list--key").rich_style.color
            assert key is not None
            shown = [desk.colours_of(f" {letter} ")[0] for letter in "oa"]
            assert key.get_truecolor().hex in shown, name
            assert ways.highlighted == 1


@pytest.mark.parametrize("name", READY_MADE)
@on_the_desk
async def test_the_words_of_the_commands_can_be_read(name: str) -> None:
    async with stand() as opened:
        desk = opened.desk
        await _wear(desk, name)
        await desk.press("ctrl+p")
        await desk.until(lambda: desk.sees("Search for commands", "Quit"), "the commands")
        await desk.settle()
        assert _contrast(*desk.colours_of("for commands")) >= 4.5
        assert _contrast(*desk.colours_of("Close Ethernity")) >= 4.5
        await desk.press("down")
        await desk.settle()
        assert _contrast(*desk.colours_of("Close Ethernity")) >= 4.5
