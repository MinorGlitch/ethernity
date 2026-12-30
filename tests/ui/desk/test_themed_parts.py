"""What the desk draws can be seen in every theme that comes with the app."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import pytest
from textual.color import Color
from textual.containers import Container, VerticalScroll

from ethernity.app.desk import palettes
from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.look import contrast, theme_of
from ethernity.app.desk.opening.backup_snapshot import Way
from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture
from ethernity.app.desk.pictures.page import PageView
from ethernity.app.desk.pictures.press import KeyTestPicture
from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture, ShownPaper
from ethernity.app.desk.pictures.wall import PageWall, PaperState
from ethernity.app.desk.printing.page_sketch import PageSketch, PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import TestedPaper as Paper
from ethernity.app.desk.widgets.ways import WayList
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.cells import (
    LARGE_ROOM,
    SMALL_ROOM,
    USUAL_ROOM,
    cells_of,
    draw,
    drawing,
    halves_in,
    hex_of,
    key_test,
    pile,
    places_of,
    stand,
)
from tests.support.desk import Desk, on_the_desk, open_desk
from tests.support.update_tasks import open_replace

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
    tests = [(USUAL_ROOM, key_test(0)), (SMALL_ROOM, key_test(0, sheets=16, needed=8))]

    async with stand(Container(picture)) as opened:
        await _wear(opened.desk, name)
        ground = hex_of(picture.wall_look().page.ground)
        for size, facts in tests:
            picture.facts = facts
            cells = draw(picture, size)
            halves = [half for line in cells for cell in line for half in (cell.upper, cell.lower)]
            assert _faint(halves, ground) == {}, size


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


@pytest.mark.parametrize("name", EVERY_LOOK)
@pytest.mark.parametrize(
    ("count", "size"),
    [(3, USUAL_ROOM), (100, LARGE_ROOM), (100, USUAL_ROOM), (300, USUAL_ROOM)],
    ids=str,
)
@on_the_desk
async def test_a_file_that_is_back_can_be_told_from_one_that_waits(
    name: str, count: int, size: tuple[int, int]
) -> None:
    """On papers with their names, on cards, on blank cards and on dots."""

    picture = FilesPicture()
    files = tuple((f"box/{number:03}.pdf", 1000) for number in range(count))

    async with stand(Container(picture)) as opened:
        opened.desk.app.animation_level = "none"
        await _wear(opened.desk, name)
        opened.desk.app.animation_level = "none"
        ground = hex_of(picture.wall_look().page.ground)
        papers, seen = [], []
        for facts in (FilesFacts(files), FilesFacts(files, count, "ready")):
            picture.facts = facts
            halves = [
                half
                for line in draw(picture, size)
                for cell in line
                if cell.letter == " "
                for half in (cell.upper, cell.lower)
            ]
            if facts.state == "waiting":
                assert _faint(halves, ground) == {}
            # Fresh paper is as pale as a light desk. Then what is printed on it is seen.
            found = Counter(half for half in halves if half != ground)
            seen.append(max(_contrast(half, ground) for half in found if found[half] >= count))
            assert seen[-1] >= 1.5 or facts.state == "waiting"
            papers.append(found.most_common(1)[0][0])
        waiting, back = papers
        assert _contrast(waiting, back) >= 1.5
        # The files that are back are what one sees first, on a light desk too.
        assert seen[1] > 1.2 * seen[0]


def _green(number: int, page: PageSketch | None = None) -> ShownPaper:
    """A good page of a backup. Without a sketch the picture can only say that it is good."""
    return ShownPaper(Paper("backup", number, 100, 9, frozenset(range(9))), page)


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_the_tick_on_a_green_paper_can_be_read(name: str) -> None:
    picture = ScanPicture()
    async with stand(Container(picture)) as opened:
        await _wear(opened.desk, name)
        opened.desk.app.animation_level = "none"
        # So many that a paper is five cells wide, and three.
        for count in (30, 60, 100):
            picture.facts = ScanFacts(papers=tuple(map(_green, range(1, count + 1))), over=True)
            ticks = {
                (cell.ink, cell.lower)
                for line in draw(picture, USUAL_ROOM)
                for cell in line
                if cell.letter == "\u2713"
            }
            assert ticks and all(_contrast(*tick) >= 4.5 for tick in ticks)


@pytest.mark.parametrize("name", EVERY_LOOK)
@on_the_desk
async def test_the_tick_that_is_drawn_on_a_green_paper_can_be_seen(name: str) -> None:
    """The others show their codes, for which the papers have an even number of cells."""

    page = page_sketch("forge", "A4", PrintedDocument("backup", made_by="backup"), 2, 9)
    papers = (*(_green(number, page) for number in range(2, 10)), _green(1))
    picture = ScanPicture()
    async with stand(Container(picture)) as opened:
        await _wear(opened.desk, name)
        opened.desk.app.animation_level = "none"
        picture.facts = ScanFacts(papers=papers, over=True)
        cells = draw(picture, USUAL_ROOM)
        look = picture.wall_look().page
        ground, ink = hex_of(look.ground), hex_of(look.ink)
        paper = places_of(cells, ground.__ne__)[-1]
        assert paper.width % 2 == 0
        colours = Counter(halves_in(cells, paper))
        assert colours[ink] == 4
        (green, _), *_ = colours.most_common(1)
        assert _contrast(ink, green) >= 4.5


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
    async with open_desk(DeskApp(settings_file=DEFAULT_CONFIG_PATH)) as desk:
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
        ways.ways = (Way("open_files", "Open the files"), Way("add_sheets", "Add shards"))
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
