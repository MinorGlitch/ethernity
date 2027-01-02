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
from ethernity.app.desk.backup_edits import edit_files
from ethernity.app.desk.look import DESK_THEME, contrast, theme_of
from ethernity.app.desk.opening.backup_snapshot import Way
from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture
from ethernity.app.desk.pictures.page import PageView
from ethernity.app.desk.pictures.press import KeyTestPicture
from ethernity.app.desk.pictures.scan import ScanFacts, ScanPicture, ShownPaper
from ethernity.app.desk.pictures.wall import PageWall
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
    hex_of,
    key_test,
    pile,
    stand,
)
from tests.support.desk import Desk, open_desk
from tests.support.update_tasks import open_replace

READY_MADE = [name for name in palettes.names() if name not in (palettes.USUAL, palettes.TERMINAL)]
EVERY_LOOK = [palettes.USUAL, *READY_MADE]


async def _wear(desk: Desk, name: str) -> None:
    """Take this theme while the desk is open, as Settings does."""

    theme = DESK_THEME
    if name != palettes.USUAL:
        # With a name of its own, so that the app sees another theme each time.
        theme = replace(theme_of(palettes.find(name, Path("unused"))), name=name)
        desk.app.register_theme(theme)
    desk.app.theme = theme.name
    # The text is identical across themes. Wait for the stylesheet to reach the screen.
    assert theme.background is not None
    ground = Color.parse(theme.background)
    await desk.until(
        lambda: desk.app.current_theme == theme and desk.app.screen.styles.background == ground,
        f"the colours of {name}",
    )


def _contrast(one: str, other: str) -> float:
    return contrast(Color.parse(one), Color.parse(other))


def _assert_visible(halves: Iterable[str], ground: str) -> None:
    """Each substantial patch of paper must stand out from the desk."""
    counts = Counter(half for half in halves if half != ground)
    patches = {colour: size for colour, size in counts.items() if size >= 40}
    assert patches, "No paper visible on the desk"
    for colour in patches:
        assert _contrast(colour, ground) >= 1.3, (colour, ground)


# The pictures


@pytest.mark.parametrize("name", EVERY_LOOK)
async def test_progress_contrast(name: str, subtests: pytest.Subtests) -> None:
    """Compare the same theme across the progress pictures in one mounted desk."""
    keys, files, scan = KeyTestPicture(), FilesPicture(), ScanPicture()
    async with stand(Container(keys, files, scan)) as opened:
        opened.desk.app.animation_level = "none"
        await _wear(opened.desk, name)
        # Three sheets with room for their print, and sixteen small cards.
        for size, facts in (
            (USUAL_ROOM, key_test(0)),
            (SMALL_ROOM, key_test(0, sheets=16, needed=8)),
        ):
            with subtests.test(sheets=facts.sheets):
                keys.facts = facts
                halves = (
                    half
                    for line in draw(keys, size)
                    for cell in line
                    for half in (cell.upper, cell.lower)
                )
                _assert_visible(halves, hex_of(keys.wall_look().page.ground))
        # Papers with names, cards, blank cards and dots.
        for count, size in (
            (3, USUAL_ROOM),
            (100, LARGE_ROOM),
            (100, USUAL_ROOM),
            (300, USUAL_ROOM),
        ):
            with subtests.test(files=count, size=size):
                _assert_file_contrast(files, count, size)
        with subtests.test("scan ticks"):
            _assert_scan_ticks(scan)


@pytest.mark.parametrize("name", EVERY_LOOK)
async def test_discarded_pages_and_passphrase_contrast(name: str) -> None:
    view, wall = PageView(), PageWall()
    view.document = replace(pile("guide").document, holds_passphrase=True)
    view.styles.width, view.styles.height = 52, 26
    discarded = pile("sheet", state="given up", number=1), pile("sheet", state="unsaved", number=2)
    async with stand(Container(view), VerticalScroll(wall)) as opened:
        await _wear(opened.desk, name)
        for sheet in discarded:
            wall.piles = (sheet,)
            _assert_visible(
                (half for row in drawing(wall).halves for half in row),
                hex_of(wall.wall_look().page.ground),
            )
        lines = cells_of(view.render_line(y) for y in range(view.size.height))
        (words,) = (line for line in lines if "PASSPHRASE" in "".join(cell.letter for cell in line))
        (own,) = {(cell.ink, cell.lower) for cell in words if cell.letter in "PASHRE"}
        assert _contrast(*own) >= 4.5
        look = wall.wall_look().passphrase
        assert (hex_of(look.ink), hex_of(look.ground)) == own


def _assert_file_contrast(picture: FilesPicture, count: int, size: tuple[int, int]) -> None:
    files = tuple((f"box/{number:03}.pdf", 1000) for number in range(count))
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
            _assert_visible(halves, ground)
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


def _assert_scan_ticks(picture: ScanPicture) -> None:
    # Very small papers use a text tick.
    for count in (30, 60, 100):
        picture.facts = ScanFacts(papers=tuple(map(_green, range(1, count + 1))), over=True)
        ticks = {
            (cell.ink, cell.lower)
            for line in draw(picture, USUAL_ROOM)
            for cell in line
            if cell.letter == "\u2713"
        }
        assert ticks and all(_contrast(*tick) >= 4.5 for tick in ticks)

    # A paper with an even number of columns uses a drawn tick.
    page = page_sketch("forge", "A4", PrintedDocument("backup", made_by="backup"), 2, 9)
    papers = (*(_green(number, page) for number in range(2, 10)), _green(1))
    picture.facts = ScanFacts(papers=papers, over=True)
    cells = draw(picture, USUAL_ROOM)
    ink = hex_of(picture.wall_look().page.ink)
    # A drawn tick must contrast with the tinted paper beside it, whatever its shape.
    neighbours = {
        adjacent
        for line in cells
        for index, cell in enumerate(line)
        for half in ("upper", "lower")
        if getattr(cell, half) == ink
        for near in line[max(0, index - 1) : index + 2]
        if (adjacent := getattr(near, half)) != ink
    }
    assert neighbours and all(_contrast(ink, colour) >= 4.5 for colour in neighbours)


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


async def test_a_spare_sheet_of_a_new_backup_can_be_seen(
    tmp_path: Path, subtests: pytest.Subtests
) -> None:
    (tmp_path / "will.txt").write_text("the house goes to Ada")
    async with open_desk(DeskApp(settings_file=DEFAULT_CONFIG_PATH)) as desk:
        edit_files(desk.tasks.backup, (tmp_path / "will.txt",), True)
        await desk.open_new_backup()
        await _check_spare(desk, subtests)


async def test_a_spare_sheet_to_replace_can_be_seen(
    tmp_path: Path, subtests: pytest.Subtests
) -> None:
    async with open_replace(tmp_path) as replacing:
        await _check_spare(replacing.desk, subtests)


async def _check_spare(desk: Desk, subtests: pytest.Subtests) -> None:
    def visible() -> bool:
        cards = desk.app.screen.query(".card.-spare")
        return bool(cards) and cards.first().is_on_screen

    await desk.until(visible, "the first spare sheet on screen")
    for name in EVERY_LOOK:
        with subtests.test(theme=name):
            await _wear(desk, name)
            assert _contrast(*_spare(desk)) >= 1.3


# Words


async def test_a_list_of_ways_takes_the_colours_of_another_theme() -> None:
    ways = WayList()

    async with stand(ways) as opened:
        desk = opened.desk
        ways.ways = (Way("open_files", "Open the files"), Way("add_sheets", "Add shards"))
        await opened.wait_to_see("Open the files", "Add shards")
        await desk.press("tab", "down")
        for name in (*READY_MADE, palettes.USUAL):
            await _wear(desk, name)
            key = ways.get_visual_style("way-list--key").rich_style.color
            assert key is not None
            shown = [desk.colours_of(f" {letter} ")[0] for letter in "oa"]
            assert key.get_truecolor().hex in shown, name
            assert ways.highlighted == 1


@pytest.mark.parametrize("name", READY_MADE)
async def test_the_words_of_the_commands_can_be_read(name: str) -> None:
    async with stand() as opened:
        desk = opened.desk
        await _wear(desk, name)
        await desk.press("ctrl+p")
        await desk.until(
            lambda: desk.sees("Search for commands", "Close Ethernity"), "the commands"
        )
        assert _contrast(*desk.colours_of("for commands")) >= 4.5
        assert _contrast(*desk.colours_of("Close Ethernity")) >= 4.5
        await desk.press("down")
        assert _contrast(*desk.colours_of("Close Ethernity")) >= 4.5
