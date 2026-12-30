"""The dots of the logo, and how they move."""

from __future__ import annotations

from itertools import pairwise
from math import hypot

import pytest

from ethernity.app.desk.pictures.dots import (
    DEEP,
    FLIGHT,
    LIGHT,
    LOGO,
    LOGO_CELLS,
    LOGO_WIDTH,
    PLAIN,
    cells_of,
    logo_moment,
)

_PHASES = [frame / 36 for frame in range(36)]
# The loop up to where the first loose square stands.
_LOOP = {cell for cell in LOGO_CELLS if cell[0] < 29}


def test_the_dots_are_read_from_the_drawing() -> None:
    assert cells_of(["#.", ".#"]) == {(0, 0), (1, 1)}
    assert len({len(row) for row in LOGO}) == 1
    assert LOGO_WIDTH == 42


@pytest.mark.parametrize("phase", _PHASES)
def test_the_loop_is_whole_at_every_moment(phase: float) -> None:
    moment = logo_moment(phase)
    assert _LOOP <= set(moment)
    assert set(moment.values()) <= {DEEP, PLAIN, LIGHT}


def test_the_swell_moves_and_has_a_shadow_and_a_crest() -> None:
    moments = [logo_moment(phase) for phase in _PHASES]
    assert all(before != after for before, after in pairwise(moments))
    assert all({DEEP, PLAIN, LIGHT} == set(moment.values()) for moment in moments)


def test_the_swell_runs_from_the_left_end_of_the_loop_to_the_open_one() -> None:
    def crest(frame: int) -> float:
        """How far the nearest dot of a crest is from the left end of the loop."""
        moment = logo_moment(frame / 36)
        return min(hypot(x, y - 8) for x, y in _LOOP if moment[x, y] == LIGHT)

    distances = [crest(frame) for frame in (6, 12, 18, 24, 30)]
    assert distances[0] == 0
    assert all(before < after for before, after in pairwise(distances))


def test_the_swell_is_a_dot_higher_than_the_loop() -> None:
    outside = {cell for phase in _PHASES for cell in logo_moment(phase)} - LOGO_CELLS
    assert any(y < 0 for _, y in outside)
    assert min(x for x, _ in outside) == -1


@pytest.mark.parametrize("flight", [0, 3, 8, FLIGHT])
def test_a_square_flies_no_further_than_it_may(flight: int) -> None:
    furthest = max(x for phase in _PHASES for x, _ in logo_moment(phase, flight))
    assert furthest <= LOGO_WIDTH - 1 + flight


def test_a_square_flies_off_to_the_right() -> None:
    furthest = max(x for phase in _PHASES for x, _ in logo_moment(phase))
    assert furthest > LOGO_WIDTH
