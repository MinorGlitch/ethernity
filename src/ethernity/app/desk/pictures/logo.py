"""Draw the logo at the current animation frame."""

from __future__ import annotations

from functools import lru_cache

from rich.segment import Segment
from rich.style import Style
from textual.color import Color, Gradient
from textual.geometry import Size
from textual.reactive import reactive
from textual.strip import Strip

from ethernity.app.desk.pictures.canvas import colours_of
from ethernity.app.desk.pictures.dots import (
    DEEP,
    FLIGHT,
    LOGO,
    LOGO_CELLS,
    LOGO_WIDTH,
    PLAIN,
    logo_moment,
)
from ethernity.app.desk.pictures.drawing import Ticking

# The logo has free room around it: three rows of dots above, two below, and a column on each
# side. The swell is a dot higher than the loop, and the squares fly off to the right and up. Two
# rows of dots make one line.
_LOGO_ABOVE, _LOGO_BELOW = 3, 2
_LOGO_LINES = (_LOGO_ABOVE + len(LOGO) + _LOGO_BELOW) // 2
_LOGO_COLUMNS = LOGO_WIDTH + 2
# One round of the swell, and the moments of it that are drawn.
_LOGO_ROUND = 1.8
_LOGO_FRAMES = 36
_LOGO_STILL = dict.fromkeys(LOGO_CELLS, PLAIN)


class Logo(Ticking):
    """The loop that falls apart into squares. While it ``moves``, a swell runs along the loop."""

    COMPONENT_CLASSES = {"logo--start", "logo--end", "logo--deep", "logo--light"}
    ALLOW_SELECT = False

    frames_per_second = _LOGO_FRAMES / _LOGO_ROUND
    moves: reactive[bool] = reactive(False)
    # The moment of the round that is drawn. None while the logo stands still.
    frame: reactive[int | None] = reactive(None)

    def watch_moves(self, moves: bool) -> None:
        self.tick(moves)
        if not moves:
            self.frame = None

    def step_on(self) -> None:
        """Draw the next moment. Stand still without animations, and while nobody looks."""
        self.tick(self.moves)
        app = self.app
        if not self.moves or app.animation_level == "none" or not app.app_focus:
            self.frame = None
        else:
            self.frame = 0 if self.frame is None else (self.frame + 1) % _LOGO_FRAMES

    def render_line(self, y: int) -> Strip:
        colours = colours_of(self, ("logo--start", "logo--end", "logo--deep", "logo--light"))
        return _logo_line(y, self.size, self.frame, (self.background_colors[1], *colours))


@lru_cache(maxsize=1024)
def _logo_line(y: int, room: Size, frame: int | None, look: tuple[Color, ...]) -> Strip:
    """One line of the logo at one moment. The same lines come again with every round."""
    ground, start, end, deep, light = look
    width, height = room
    # As large as the room allows, in whole steps, so that every dot stays a clean square.
    step = max(1, min(width // _LOGO_COLUMNS, height // _LOGO_LINES))
    # In the middle of the room. A square flies as far as there is room to the right.
    left = (width - step * LOGO_WIDTH) // 2
    flight = max(0, min(FLIGHT, (width - left) // step - LOGO_WIDTH))
    dots = _LOGO_STILL if frame is None else logo_moment(frame / _LOGO_FRAMES, flight)
    rows = [(2 * y + half) // step - _LOGO_ABOVE for half in (0, 1)]
    colours = Gradient((0, start), (1, end))
    last = step * LOGO_WIDTH - 1

    def half(column: int, row: int) -> Color:
        tone = dots.get(((column - left) // step, row))
        if tone is None:
            return ground
        colour = colours.get_color(min(1.0, max(0.0, (column - left) / last)))
        if tone == PLAIN:
            return colour
        return colour.blend(deep, 0.32) if tone == DEEP else colour.blend(light, 0.5)

    def cell(column: int) -> Segment:
        upper, lower = (half(column, row) for row in rows)
        return Segment("\u2580", Style(color=upper.rich_color, bgcolor=lower.rich_color))

    # Cells of one colour become one piece, or a moving logo would send far more than it shows.
    return Strip([cell(column) for column in range(width)], width).simplify()
