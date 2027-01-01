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


def test_the_loop_stays_whole_as_the_swell_crosses_it() -> None:
    moments = [logo_moment(phase) for phase in _PHASES]
    for frame, moment in enumerate(moments):
        assert _LOOP <= moment.keys(), frame
        assert set(moment.values()) == {DEEP, PLAIN, LIGHT}, frame
    assert all(before != after for before, after in pairwise(moments))

    # Distance of the nearest crest from the left end of the loop.
    distances = [
        min(hypot(x, y - 8) for x, y in _LOOP if moment[x, y] == LIGHT) for moment in moments[6::6]
    ]
    assert distances[0] == 0
    assert all(before < after for before, after in pairwise(distances))

    outside = {cell for moment in moments for cell in moment} - LOGO_CELLS
    assert any(y < 0 for _, y in outside)
    assert min(x for x, _ in outside) == -1
    assert LOGO_WIDTH < max(x for x, _ in outside) <= LOGO_WIDTH - 1 + FLIGHT


@pytest.mark.parametrize("flight", [0, 3, 8])
def test_a_square_flies_no_further_than_it_may(flight: int) -> None:
    furthest = max(x for phase in _PHASES for x, _ in logo_moment(phase, flight))
    assert furthest <= LOGO_WIDTH - 1 + flight
