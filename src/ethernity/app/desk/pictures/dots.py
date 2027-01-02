"""The dots of the logo, and how they move: a swell runs along the loop, squares stream off its end.

Nothing here draws. Home draws the dots in a terminal, scripts/build_icons.py in the pictures of the
README and of the tray.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping, Sequence
from functools import lru_cache

LOGO = """\
.......#####..................##..##......
.....##########..........###..##..##......
...##############......#####..##..##......
..################....#######.............
.######......######..######...###.##..##..
.#####........#####.######....###.##..##..
#####...........##.######.........##..##..
#####.............#####...................
####.............#####.............###.###
####............######.#...........###.###
#####..........######.###..........###.###
#####.........######.#####......##........
.#####.......######..######.....##..##....
..################....############..##....
...##############......#########..........
....###########..........#######.##.......
......######................####..#.......
""".splitlines()
LOGO_WIDTH = len(LOGO[0])

Cell = tuple[int, int]
# How bright a dot is while the swell passes it: in its shadow, as it always is, or on its crest.
DEEP, PLAIN, LIGHT = 0, 1, 2

# How many dots of the loop one swell is long, and how far a square flies if nothing is in its way.
SWELL_LENGTH = 21
FLIGHT = 10

_SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
_AROUND = tuple((x, y) for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y)


def cells_of(drawing: Sequence[str]) -> set[Cell]:
    return {(x, y) for y, row in enumerate(drawing) for x, dot in enumerate(row) if dot == "#"}


def _spread(cells: set[Cell], start: Cell, distance: float) -> dict[Cell, float]:
    """Measure how far along the strand each connected cell is from the start."""
    distances = {start: distance}
    queue = [(distance, start)]
    while queue:
        travelled, (x, y) = heapq.heappop(queue)
        if travelled > distances[x, y]:
            continue
        for dx, dy in _AROUND:
            cell = (x + dx, y + dy)
            corner = dx and dy and (x + dx, y) not in cells and (x, y + dy) not in cells
            if cell not in cells or corner:
                continue
            reached = travelled + (1.41 if dx and dy else 1)
            if reached < distances.get(cell, math.inf):
                distances[cell] = reached
                heapq.heappush(queue, (reached, cell))
    return distances


def _strand_distances(cells: set[Cell]) -> dict[Cell, float]:
    """Follow the loop from its left end, continuing where it ducks under the crossing."""
    over = _spread(cells, (0, 8), 0)
    under_start = min(
        (cell for cell in cells - set(over) if 22 <= cell[0] <= 25), key=lambda cell: cell[::-1]
    )
    raw = over | _spread(cells - set(over), under_start, over[17, 6] + 7)

    smoothed = {}
    for x, y in raw:
        nearby = [
            raw[x + dx, y + dy]
            for dx in range(-3, 4)
            for dy in range(-3, 4)
            if dx * dx + dy * dy < 11
            and (x + dx, y + dy) in raw
            and abs(raw[x + dx, y + dy] - raw[x, y]) < 6
        ]
        smoothed[x, y] = sum(nearby) / len(nearby)
    return smoothed


def _rim_distances(cells: set[Cell], strand: dict[Cell, float]) -> dict[Cell, float]:
    """Find the empty cells a swell can grow into, leaving the gaps at the crossing open."""
    rim = {}
    for x in range(-1, 32):
        for y in range(-1, 18):
            if (x, y) in cells:
                continue
            touching = [strand[x + dx, y + dy] for dx, dy in _SIDES if (x + dx, y + dy) in strand]
            nearby = [
                strand[x + dx, y + dy]
                for dx in range(-2, 3)
                for dy in range(-2, 3)
                if (x + dx, y + dy) in strand
            ]
            if touching and max(nearby) - min(nearby) < 9:
                rim[x, y] = sum(touching) / len(touching)
    return rim


def _loose_squares(cells: set[Cell]) -> list[set[Cell]]:
    remaining = set(cells)
    squares = []
    while remaining:
        stack = [remaining.pop()]
        square = set(stack)
        while stack:
            x, y = stack.pop()
            touching = {(x + dx, y + dy) for dx, dy in _SIDES} & remaining
            remaining -= touching
            square |= touching
            stack.extend(touching)
        squares.append(square)
    return sorted(squares, key=min)


LOGO_CELLS = cells_of(LOGO)


@lru_cache(maxsize=1)
def _parts() -> tuple[dict[Cell, float], dict[Cell, float], list[set[Cell]]]:
    """The loop and the cells around it, each with its distance along the loop, and the squares."""
    strand = _strand_distances(LOGO_CELLS)
    return strand, _rim_distances(LOGO_CELLS, strand), _loose_squares(LOGO_CELLS - set(strand))


def _tone_of(swell: float) -> int:
    return DEEP if swell < 0.22 else PLAIN if swell < 0.84 else LIGHT


def _moving_square(square: set[Cell], progress: float, flight: float) -> dict[Cell, int]:
    """Move a square from the open end to its place (0 to 1), then away while shrinking (to 2)."""
    left, top = min(x for x, _ in square), min(y for _, y in square)
    width = max(x for x, _ in square) - left + 1
    height = max(y for _, y in square) - top + 1
    middle = sum(y for _, y in square) / len(square)

    if progress < 1:
        start_x, start_y = (23, 3) if middle < 8 else (25, 13)
        x, y = start_x + (left - start_x) * progress, start_y + (top - start_y) * progress
        scale = 1.0
    else:
        away = progress - 1
        x, y = left + flight * away, top + (middle - 8) * 0.45 * away
        scale = 1 - away * away
    if scale < 0.08:
        return {}

    tone = _tone_of(1 if progress < 0.35 else 0.5)
    return {
        (round(x) + dx, round(y) + dy): tone
        for dx in range(max(1, math.ceil(width * scale - 0.2)))
        for dy in range(max(1, math.ceil(height * scale - 0.2)))
    }


@lru_cache(maxsize=256)
def logo_moment(phase: float, flight: float = FLIGHT) -> Mapping[Cell, int]:
    """The dots at one moment of the cycle, which the phase runs through from 0 to 1.

    Each dot has its tone. Some are outside the logo: the swell is a dot higher than the loop, and
    the squares fly ``flight`` dots to the right of their places before they are gone.
    """
    strand, rim, loose = _parts()
    moment: dict[Cell, int] = {}
    for index, square in enumerate(loose):
        progress = (phase + index * 0.618) % 1
        moment |= _moving_square(square, progress + 1, flight)
        moment |= _moving_square(square, progress, flight)

    for cells, threshold in ((strand, -1), (rim, 0.7)):
        for (x, y), distance in cells.items():
            swell = 0.5 + 0.5 * math.cos(2 * math.pi * (distance / SWELL_LENGTH - phase))
            if swell > threshold:
                moment[x, y] = _tone_of(swell)
    return moment


__all__ = [
    "DEEP",
    "FLIGHT",
    "LIGHT",
    "LOGO",
    "LOGO_CELLS",
    "LOGO_WIDTH",
    "PLAIN",
    "Cell",
    "cells_of",
    "logo_moment",
]
