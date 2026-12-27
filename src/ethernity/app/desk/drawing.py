"""What the pictures of a run and of a test share: small papers, and a picture that moves.

A picture draws on a canvas of cells. A paper that is smaller than its place is drawn on a canvas of
its own first and then laid down, so that hundreds of them cost little.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import lru_cache
from time import monotonic
from typing import NamedTuple, Protocol

from rich.style import Style
from textual.color import Color
from textual.geometry import Region, Size
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget

from ethernity.app.desk.pictures import (
    Canvas,
    CanvasLine,
    Document,
    Look,
    PageWall,
    PrintedPage,
    WallLook,
    letters_of,
)
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.shown_text import shown_text

# How often in a second a picture that moves is drawn.
_FRAMES = 20

# The key at its smallest. Every "#" is a half cell. The shaft goes on from the ring to the right
# end, and the bit hangs from it.
KEY_SIZE = Size(19, 8)
_RING = (
    "..#####..",
    ".#######.",
    "###...###",
    "##.....##",
    "##.....##",
    "###...###",
    ".#######.",
    "..#####..",
)


class DrawPage(Protocol):
    """Tells how a page of a document looks. It reads files, so it is called in a thread."""

    def __call__(self, document: DocumentPages, /, page: int = 1) -> Document: ...


class SmallPicture(NamedTuple):
    """A small page on a canvas of its own, and how many half lines of it are the page."""

    canvas: Canvas
    rows: int


def half_lines(columns: int, ratio: float) -> int:
    return max(1, round(columns * ratio))


def lay(canvas: Canvas, x: int, y: int, picture: SmallPicture, ground: Color, seen: float) -> None:
    shown = picture if seen >= 1 else faded(picture, ground, seen)
    canvas.put(x, y, shown.canvas, rows=shown.rows, through=ground)


# Hundreds of pages are seen equally well, so each is mixed with the ground only once.
@lru_cache(maxsize=64)
def faded(picture: SmallPicture, ground: Color, seen: float) -> SmallPicture:
    canvas = Canvas(picture.canvas.area.width, picture.canvas.area.height // 2, ground)
    canvas.put(0, 0, picture.canvas, rows=picture.rows, seen=seen, through=ground)
    return SmallPicture(canvas, picture.rows)


def draw_key(canvas: Canvas, place: Region, colour: Color) -> None:
    """Draw a key that fills its place. The height says how large it is."""

    times = place.height / KEY_SIZE.height
    across = _in_steps(len(_RING[0]), _rounded(len(_RING[0]) * times))
    down = _in_steps(len(_RING), place.height)

    def fill(left: int, top: int, right: int, bottom: int) -> None:
        corner = place.offset + (left, top)
        canvas.fill(Region.from_corners(*corner, *(place.offset + (right, bottom))), colour)

    for row, dots in enumerate(_RING):
        for column, dot in enumerate(dots):
            if dot == "#":
                fill(across[column], down[row], across[column + 1], down[row + 1])
    # The shaft is a quarter as thick as the key is high, in the middle or just below it.
    thick = _rounded(2 * times)
    shaft = (place.height - thick + 1) // 2
    fill(across[-1], shaft, place.width, shaft + thick)
    # Two teeth, each with a gap at its right.
    tooth, gap = thick, _rounded(times)
    for right in (place.width - gap, place.width - 2 * gap - tooth):
        fill(right - tooth, shaft + thick, right, _rounded(7 * times))


def _rounded(length: float) -> int:
    return int(length + 0.5)


def _in_steps(count: int, length: int) -> list[int]:
    """Where each of ``count`` dots begins over this length, the same from both ends."""

    first = [_rounded(step * length / count) for step in range(count // 2 + 1)]
    return first + [length - first[count - step] for step in range(len(first), count + 1)]


def clipped(words: str, room: int) -> str:
    """The words as far as they fit into ``room`` cells, with a sign when some are left out."""

    letters = letters_of(shown_text(words))
    if sum(cells for _, cells in letters) <= room:
        return "".join(letter for letter, _ in letters)
    if room < 1:
        return ""
    kept, used = [], 0
    for letter, cells in letters:
        used += cells
        if used > room - 1:
            break
        kept.append(letter)
    return "".join(kept) + "…"


def clipped_middle(words: str, room: int, *, end: int) -> str:
    """The same with the last ``end`` cells kept and the sign before them.

    The names of a series differ at their end: "scan-2024-001.jpg", "scan-2024-002.jpg".
    """

    letters = letters_of(shown_text(words))
    if sum(cells for _, cells in letters) <= room or room < 4:
        return clipped(words, room)
    kept, left = [], min(end, 2 * room // 3)
    for letter, cells in reversed(letters):
        left -= cells
        if left < 0:
            break
        kept.append(letter)
    tail = "".join(reversed(kept))
    head = clipped(words, room - sum(cells for _, cells in letters_of(tail)))
    return f"{head}{tail}"


def paper_and_ink(page: PrintedPage, look: Look) -> tuple[Color, Color]:
    """The colours of a page: its own, or else those of the wall."""

    return (
        look.paper if page.paper is None else Color.parse(page.paper),
        look.ink if page.ink is None else Color.parse(page.ink),
    )


class Ticking(Widget):
    """A widget that steps on again and again, but only while it is seen and has asked for it."""

    _ticks: Timer | None = None
    _is_seen = False

    def on_mount(self) -> None:
        self._ticks = self.set_interval(1 / _FRAMES, self.step_on, pause=True)

    def on_show(self) -> None:
        self._is_seen = True
        self.step_on()

    def on_hide(self) -> None:
        self._is_seen = False
        self.tick(False)

    def tick(self, goes_on: bool) -> None:
        """Say whether there is a next step."""

        if self._ticks is None:
            return
        if goes_on and self._is_seen:
            self._ticks.resume()
        else:
            self._ticks.pause()

    def step_on(self) -> None:
        raise NotImplementedError


class Drawing(PageWall, Ticking):
    """A picture that fills its place, with the colours of the wall of piles.

    ``clock`` tells the seconds. A test gives its own and calls ``step_on``.
    """

    def __init__(self, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        self._clock = clock
        self._lines: Sequence[CanvasLine] = ()
        self._strips: tuple[Strip, ...] = ()
        # Whether the step before this one still moved. Then one more draw follows, the last one.
        self._is_unfinished = False

    def step_on(self) -> None:
        """Draw the next moment, and once more after the last one that moved, however late.

        Only a draw that was asked for here can be the last one. Textual also draws a picture
        for the sake of its neighbours, and shows nothing of that.
        """
        moving = self.is_moving()
        goes_on = moving or self._is_unfinished
        if goes_on:
            self.refresh()
        self._is_unfinished = moving
        self.tick(goes_on)

    def is_moving(self) -> bool:
        return False

    @property
    def is_still(self) -> bool:
        return self.app.animation_level == "none"

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return container.height

    def render_lines(self, crop: Region) -> list[Strip]:
        width, height = self.size
        look = self.wall_look()
        canvas = Canvas(width, height, look.page.ground)
        if width > 0 and height > 0:
            self.draw(canvas, width, height, look)
        self._keep_strips(canvas.lines())
        return super().render_lines(crop)

    def _keep_strips(self, lines: Sequence[CanvasLine]) -> None:
        """Make the strips of these lines. Most did not change since the last moment."""

        if len(lines) == len(self._lines):
            before = zip(lines, self._lines, self._strips, strict=True)
            strips = [strip if line == old else line.strip() for line, old, strip in before]
        else:
            strips = [line.strip() for line in lines]
        self._lines, self._strips = lines, tuple(strips)

    def render_line(self, y: int) -> Strip:
        if 0 <= y < len(self._strips):
            return self._strips[y]
        return Strip.blank(self.size.width, Style(bgcolor=self.background_colors[1].rich_color))

    def draw(self, canvas: Canvas, width: int, height: int, look: WallLook) -> None:
        raise NotImplementedError


__all__ = [
    "KEY_SIZE",
    "DrawPage",
    "Drawing",
    "SmallPicture",
    "Ticking",
    "clipped",
    "clipped_middle",
    "draw_key",
    "faded",
    "half_lines",
    "lay",
    "paper_and_ink",
]
