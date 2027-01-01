"""Read the pictures of a run off the screen: every page in its place, and the test of the key."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, NamedTuple

from textual.color import Color
from textual.screen import Screen

from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.pictures.press import KeyTestPicture, PageGrid
from ethernity.app.desk.pictures.wall import PageWall, WallLook
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.app.desk.screens.run import Blocks
from ethernity.app.desk.widgets.controls import PageProgress
from tests.support.cells import drawing
from tests.support.runs import HeldBackup, OpenRun, backup_job, open_run
from tests.support.samples import USUAL_WINDOW

# Seconds after which a page has turned white, after which the test takes the place of the white
# pages, and after which one line of the test is at its end.
WHITE, NEXT, LINE = 0.35, 0.7, 0.75
# The opened backup stays at least as long as the first, and is gone after the second.
STAYS, READ = 3.0, 6.0
# So often is the clock looked at before every picture has had its turn.
_LOOKS = 10

_TICKS = re.compile(r"([✓×]) (Shard \d+|Key|Backup|\d+ files?)")
_LINES = frozenset("━┃┓┛┗┏┫┣┳┻╋")


class Place(NamedTuple):
    """A page on the grid: its corner, its size in half cells, and how it looks."""

    y: int
    x: int
    height: int
    width: int
    look: str


def places(screen: Screen[Any]) -> list[Place]:
    """Every page on the grid, line by line.

    A page is "dark" before it is drawn, "grey" once it is drawn and "white" once it was read
    back. "faded" is anything else, such as a page that the run will not keep.
    """

    grid = _shown(screen, PageGrid)
    look, halves = grid.wall_look(), drawing(grid).halves
    ground, paper = _hex(look.page.ground), _paper(grid, look)
    left = {
        (y, x) for y, row in enumerate(halves) for x, colour in enumerate(row) if colour != ground
    }
    found = []
    while left:
        cells = _together(min(left), left)
        rows, columns = {y for y, _ in cells}, {x for _, x in cells}
        brightest = max((Color.parse(halves[y][x]) for y, x in cells), key=_brightness)
        size = len(rows), len(columns)
        assert len(cells) == size[0] * size[1], "A page is no rectangle, or two of them touch"
        found.append(Place(min(rows), min(columns), *size, _look_of(brightest, look, paper)))
    return sorted(found)


def pages(screen: Screen[Any]) -> list[str]:
    """How each page looks, line by line."""
    return [place.look for place in places(screen)]


def _together(start: tuple[int, int], left: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """The cells that touch each other from ``start`` on. They are taken out of ``left``."""

    left.discard(start)
    cells, waiting = {start}, deque([start])
    while waiting:
        y, x = waiting.popleft()
        for beside in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
            if beside in left:
                left.discard(beside)
                cells.add(beside)
                waiting.append(beside)
    return cells


def _paper(grid: PageGrid, look: WallLook) -> Color:
    own = grid.pdfs[0].pile.document.page.paper
    return look.page.paper if own is None else Color.parse(own)


def _look_of(colour: Color, look: WallLook, paper: Color) -> str:
    dark = _brightness(look.unchecked)
    seen = round((_brightness(colour) - dark) / (_brightness(paper) - dark), 2)
    return {0.0: "dark", 0.3: "grey", 1.0: "white"}.get(seen, "faded")


def _brightness(colour: Color) -> float:
    return sum(colour.rgb) / 3


def _hex(colour: Color) -> str:
    return colour.rich_color.get_truecolor().hex


def words(screen: Screen[Any], picture: type[PageGrid] | type[KeyTestPicture]) -> str:
    """All words in a picture."""
    return "\n".join(drawing(_shown(screen, picture)).letters)


def signs(screen: Screen[Any]) -> list[str]:
    """What the test of the key says has passed or failed, for example "✓ Sheet 1", "× Key"."""
    found = _TICKS.findall(words(screen, KeyTestPicture))
    return sorted(f"{sign} {name}" for sign, name in found)


def lines(screen: Screen[Any]) -> set[str]:
    """Which of the lines that say something are in the test: "green" ones, "red" ones, or both."""

    picture = _shown(screen, KeyTestPicture)
    look = picture.wall_look()
    names = {_hex(look.checked): "green", _hex(look.failed): "red"}
    colours = {
        style.color.get_truecolor().hex
        for y in range(picture.size.height)
        for text, style, _ in picture.render_line(y)
        if style is not None and style.color is not None and _LINES.intersection(text)
    }
    return {name for colour, name in names.items() if colour in colours}


def _shown(screen: Screen[Any], picture: type[PageGrid] | type[KeyTestPicture]) -> Any:
    widget = screen.query_one(picture)
    assert widget.is_on_screen and widget.size.area, f"{picture.__name__} is not on the screen"
    return widget


def shows(screen: Screen[Any]) -> str:
    """Which picture is at the left: "pages", "test" or "piles". Never two of them."""

    kinds = {"pages": PageGrid, "test": KeyTestPicture, "piles": PageWall}
    there = [
        name
        for name, kind in kinds.items()
        for widget in screen.query(kind)
        # Both pictures of the press can do what the wall of piles does.
        if type(widget) is kind and widget.is_on_screen and widget.size.area
    ]
    assert len(there) <= 1, f"Two pictures at once: {there}"
    return there[0] if there else "nothing"


def bars(screen: Screen[Any]) -> list[PageProgress]:
    """The bars on the right, one for each PDF."""
    return list(screen.query_one(Blocks).query(PageProgress))


def filled(screen: Screen[Any]) -> list[tuple[float, float | None]]:
    """How far each bar on the right is. A bar that only says "at work" has no total."""
    return [(bar.progress, bar.total) for bar in bars(screen)]


class PressedRun(OpenRun):
    """A run that reports each page and each part of the test, with the pictures it makes."""

    @property
    def shows(self) -> str:
        return shows(self.host.screen)

    @property
    def pages(self) -> list[str]:
        return pages(self.host.screen)

    @property
    def signs(self) -> list[str]:
        return signs(self.host.screen)

    @property
    def lines(self) -> set[str]:
        return lines(self.host.screen)

    async def wait_for(self, picture: str) -> None:
        await self.desk.until(lambda: self.shows == picture, f"the {picture} at the left")

    async def wait_for_pages(self, *looks: str) -> None:
        await self.desk.until(
            lambda: self.shows == "pages" and self.pages == [*looks], f"the pages {looks}"
        )

    async def wait_for_signs(self, *names: str) -> None:
        await self.desk.until(
            lambda: self.shows == "test" and self.signs == sorted(names), f"the signs {names}"
        )

    async def ease(self, seconds: float) -> None:
        """Let time pass as it does on a screen: in small steps, each of them seen."""
        for _ in range(round(seconds * 10)):
            self.clock.now += 0.1
            seen = self.clock.looks + _LOOKS
            await self.desk.until(lambda seen=seen: self.clock.looks > seen, "the next moment")

    async def go(self, point: str) -> None:
        """Let the run do a point, and wait in a thread until all of it was reported."""
        points = self.run.points
        await self.go_before(points[points.index(point) + 1])

    async def fail(self, before: str, error: Exception) -> None:
        """Let the run fail where a point would begin, and wait for the ending."""
        await self.go_before(before)
        self.run.error = error
        await self.go_to_the_end()


def _usual(state: HeldBackup) -> RunJob:
    """A backup of 3 pages, a guide of 2, an inventory and 3 sheets."""
    return paged(3, 2)(state)


def paged(*each: int | None, sheets: int = 3, **changes: Any) -> Callable[[HeldBackup], RunJob]:
    """The job of a backup whose first PDFs were counted with so many pages. A sheet has one."""

    def job(state: HeldBackup) -> RunJob:
        assert state.set_sheet_count(sheets) is None
        made = backup_job(state)
        counts = (*each, *[1] * (len(made.plan.documents) - len(each)))
        documents = tuple(
            replace(document, pages=pages)
            for document, pages in zip(made.plan.documents, counts, strict=True)
        )
        plan = PagePlan(documents=documents, exact=None not in each)
        # The words come from the same facts as the pictures.
        told = {"plan": plan, "stories": replace(made.stories, plan=plan)}
        return replace(made, **(told | changes))

    return job


@asynccontextmanager
async def open_press(
    state: HeldBackup,
    *,
    job: Callable[[HeldBackup], RunJob] = _usual,
    makes: Sequence[DocumentPages] | None = None,
    animated: bool = False,
    size: tuple[int, int] = USUAL_WINDOW,
) -> AsyncIterator[PressedRun]:
    """Open the last look at a run that reports every step.

    It makes the PDFs that were counted, or those in ``makes``.
    """

    jobs: list[RunJob] = []

    def remembered(state: HeldBackup) -> RunJob:
        jobs.append(job(state))
        return jobs[0]

    async with open_run(state, size=size, job=remembered) as opened:
        run = PressedRun(opened.desk, opened.host, state)
        run.clock = opened.clock
        run.answers = opened.answers
        run.run.prepare(tuple(makes or jobs[0].plan.documents), needed=jobs[0].needed)
        if animated:
            run.host.animation_level = "full"
        await run.desk.until(lambda: len(run.papers) == len(jobs[0].plan.documents), "the papers")
        yield run


__all__ = [
    "LINE",
    "NEXT",
    "READ",
    "STAYS",
    "WHITE",
    "Place",
    "PressedRun",
    "bars",
    "filled",
    "lines",
    "open_press",
    "paged",
    "pages",
    "places",
    "shows",
    "signs",
    "words",
]
