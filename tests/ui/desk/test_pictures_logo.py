"""The logo on Home, read from the lines it draws."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import lru_cache

import pytest
from textual.color import Color
from textual.containers import Horizontal

from ethernity.app.desk.logo import DEEP, LIGHT, LOGO, LOGO_CELLS, PLAIN, Cell, logo_moment
from ethernity.app.desk.pictures import Logo
from tests.support.desk import Drawing, drawing
from tests.support.desk_sampler import OpenStand, stand

# The free rows of dots above the logo and below it.
_ABOVE, _BELOW = 3, 2
_PRINTED = [row.replace(".", " ").rstrip() for row in LOGO]


@dataclass(frozen=True)
class _Seen:
    """What the logo drew: its rows of dots, the colours of them, and the colours of the theme."""

    rows: list[str]
    drawing: Drawing
    colours: dict[str, str]

    def art(self) -> list[str]:
        """The dots without the free room around them."""
        filled = [row for row in self.rows if row.strip()]
        indent = min(len(row) - len(row.lstrip()) for row in filled)
        return [row[indent:].rstrip() for row in filled]

    def tones(self) -> set[str]:
        return self.drawing.colours() - {self.colours["background"].lower()}


def _seen(logo: Logo, opened: OpenStand) -> _Seen:
    colours = opened.desk.app.get_css_variables()
    ground = colours["background"].lower()
    drawn = drawing(logo)
    rows: list[str] = [
        "".join(" " if colour == ground else "#" for colour in row) for row in drawn.halves
    ]
    return _Seen(rows, drawn, colours)


@lru_cache
def _drawn(theme: str = "ethernity-desk", room: tuple[int, int] = (58, 11)) -> _Seen:
    async def run() -> _Seen:
        logo = Logo()
        async with stand(Horizontal(logo)) as opened:
            opened.desk.app.theme = theme
            logo.styles.width, logo.styles.height = room
            await opened.pilot.pause()
            return _seen(logo, opened)

    return asyncio.run(run())


def test_the_logo_is_a_loop_that_falls_apart_into_squares() -> None:
    logo = _drawn()
    assert logo.art() == _PRINTED
    assert _PRINTED[0].strip() == "#####                  ##  ##"
    # The loop is open in the middle of the left half.
    assert _PRINTED[8].startswith("####             ###")


def test_the_logo_stands_in_the_middle_of_its_room_with_a_free_line_above_and_below() -> None:
    logo = _drawn()
    assert len(logo.rows) == 22
    assert logo.rows[:_ABOVE] == [" " * 58] * _ABOVE
    assert logo.rows[-_BELOW:] == [" " * 58] * _BELOW
    assert logo.rows[_ABOVE].strip() and logo.rows[-_BELOW - 1].strip()
    widest = logo.rows[_ABOVE + 8]
    assert len(widest) - len(widest.lstrip()) == len(widest) - len(widest.rstrip()) == 8


def test_in_twice_the_room_every_dot_of_the_logo_is_twice_as_large() -> None:
    large = _drawn(room=(92, 22))
    doubled = ["".join(2 * dot for dot in row) for row in _PRINTED]
    assert large.art() == [row for row in doubled for _ in range(2)]


def test_the_logo_never_grows_by_half_a_step() -> None:
    assert _drawn(room=(80, 16)).art() == _PRINTED
    assert _drawn(room=(92, 21)).art() == _PRINTED


def test_the_logo_turns_from_the_first_colour_of_the_theme_to_the_second() -> None:
    logo = _drawn()
    widest = logo.drawing.halves[_ABOVE + 8]
    assert widest[8] == logo.colours["accent"].lower()
    assert widest[8 + 41] == logo.colours["secondary"].lower()
    ground = logo.colours["background"].lower()
    blues = [int(row[8 + 7][1:3], 16) for row in logo.drawing.halves if row[8 + 7] != ground]
    assert len(set(blues)) == 1


def test_the_logo_follows_the_theme() -> None:
    logo = _drawn("nord")
    assert logo.drawing.halves[_ABOVE + 8][8] == logo.colours["accent"].lower()


def _moments(*, moves: bool, animations: str = "full") -> list[_Seen]:
    """The logo before its first step, after it, and a quarter of a round later."""

    async def run() -> list[_Seen]:
        logo = Logo()
        async with stand(Horizontal(logo)) as opened:
            opened.desk.app.animation_level = animations
            logo.moves = moves
            logo.styles.width, logo.styles.height = 58, 11
            await opened.pilot.pause()
            logo.frame = None
            seen = [_seen(logo, opened)]
            for steps in (1, 9):
                for _ in range(steps):
                    logo.step_on()
                seen.append(_seen(logo, opened))
            return seen

    return asyncio.run(run())


def test_where_the_logo_moves_a_swell_runs_along_the_loop() -> None:
    still, first, later = _moments(moves=True)
    assert still.art() == _PRINTED
    assert first.rows != still.rows
    assert later.rows != first.rows
    # Still, a column has one colour. Moving, the shadow and the crest of the swell have their own.
    assert len(first.tones()) > len(still.tones())


def test_without_animations_the_logo_stands_still() -> None:
    still, first, later = _moments(moves=True, animations="none")
    assert first.drawing == still.drawing
    assert later.drawing == still.drawing


def test_a_logo_that_may_not_move_stands_still() -> None:
    still, first, later = _moments(moves=False)
    assert first.drawing == still.drawing
    assert later.drawing == still.drawing


def _dots(seen: _Seen, left: int, step: int) -> dict[Cell, Color]:
    """The dots that are drawn, by their places in the logo, and their colours."""
    ground = seen.colours["background"].lower()
    return {
        ((x - left) // step, row - _ABOVE): Color.parse(colour)
        for row, line in enumerate(seen.drawing.halves[::step])
        for x, colour in enumerate(line)
        if colour != ground
    }


@pytest.mark.parametrize(
    ("room", "left", "step", "flight"),
    [((58, 11), 8, 1, 8), ((44, 11), 1, 1, 1), ((102, 22), 9, 2, 4)],
    ids=["usual", "narrow", "doubled"],
)
def test_every_dot_of_a_moment_is_drawn_in_its_tone(
    room: tuple[int, int], left: int, step: int, flight: int
) -> None:
    """No dot is cut off, and a square flies only as far as there is room on the right."""

    frames = (0, 9, 20, 30, 34)

    async def run() -> list[_Seen]:
        logo = Logo()
        async with stand(Horizontal(logo)) as opened:
            logo.styles.width, logo.styles.height = room
            await opened.pilot.pause()
            seen = []
            for frame in (None, *frames):
                logo.frame = frame
                seen.append(_seen(logo, opened))
            return seen

    still, *moving = (_dots(seen, left, step) for seen in asyncio.run(run()))
    assert set(still) == LOGO_CELLS
    for frame, drawn in zip(frames, moving, strict=True):
        moment = logo_moment(frame / 36, flight)
        assert set(drawn) == set(moment)
        lighter = {
            tone: {
                drawn[cell].brightness - still[cell].brightness
                for cell in LOGO_CELLS & set(moment)
                if moment[cell] == tone
            }
            for tone in (DEEP, PLAIN, LIGHT)
        }
        # The shadow is darker than the logo that stands still, and the crest is lighter.
        assert max(lighter[DEEP]) < 0 < min(lighter[LIGHT])
        assert lighter[PLAIN] == {0}


class _Counted(Logo):
    """A logo that counts how often its clock asks it to step on."""

    steps = 0

    def step_on(self) -> None:
        self.steps += 1
        super().step_on()


def test_the_logo_steps_on_by_itself_until_it_may_no_longer_move() -> None:
    async def run() -> None:
        logo, other = _Counted(), _Counted()
        async with stand(Horizontal(logo, other)) as opened:
            until = opened.desk.until
            assert logo.frame is None
            logo.moves = other.moves = True
            await until(lambda: logo.frame is not None and logo.frame > 1, "several steps")
            logo.moves = False
            await until(lambda: logo.frame is None, "the logo to stand still")
            # A last step can still be on its way. The other logo tells when it must have come.
            seen = other.steps
            await until(lambda: other.steps > seen, "a step of the other logo")
            steps, goal = logo.steps, other.steps + 5
            await until(lambda: other.steps >= goal, "the other logo to step on")
            # The clock itself rests, not only the picture.
            assert logo.steps == steps

    asyncio.run(run())


def test_the_logo_moves_again_when_animations_come_back() -> None:
    async def run() -> None:
        logo = Logo()
        async with stand(Horizontal(logo)) as opened:
            app, until = opened.desk.app, opened.desk.until
            logo.moves = True
            await until(lambda: logo.frame is not None, "the logo to move")
            app.animation_level = "none"
            await until(lambda: logo.frame is None, "the logo to stand still")
            app.animation_level = "full"
            await until(lambda: logo.frame is not None, "the logo to move again")

    asyncio.run(run())
