"""The picture of a key, read from the half cells it fills."""

from __future__ import annotations

import re

import pytest
from textual.color import Color
from textual.geometry import Region

from ethernity.app.desk.pictures.canvas import Canvas
from ethernity.app.desk.pictures.drawing import KEY_SIZE, draw_key

GROUND, GOLD = Color.parse("#101010"), Color.parse("#f2a20d")
KEY = [
    "..#####............",
    ".#######...........",
    "###...###..........",
    "##.....############",
    "##.....############",
    "###...###....##.##.",
    ".#######.....##.##.",
    "..#####............",
]
# Fractional scales, including rounding either way and a very large window.
PLACES = [(height * 19 // 8, height) for height in (10, 12, 14, 38)]


def _drawn(width: int, height: int) -> list[str]:
    """The key in a place with free cells around it, which have to stay free."""

    canvas = Canvas(width + 6, height // 2 + 2, GROUND)
    draw_key(canvas, Region(3, 2, width, height), GOLD)
    rows = ["".join("#" if half == GOLD else "." for half in row) for row in canvas.halves]
    around = [row[:3] + row[-3:] for row in rows] + rows[:2] + rows[-2:]
    assert set("".join(around)) == {"."}
    return [row[3:-3] for row in rows[2:-2]]


@pytest.mark.parametrize("times", [1, 2, 3])
def test_a_key_of_whole_steps_is_the_small_one_made_larger(times: int) -> None:
    larger = ["".join(dot * times for dot in row) for row in KEY for _ in range(times)]

    assert _drawn(KEY_SIZE.width * times, KEY_SIZE.height * times) == larger


@pytest.mark.parametrize("size", PLACES, ids=str)
def test_a_key_of_any_size_fills_its_place_and_is_even(size: tuple[int, int]) -> None:
    width, height = size
    key = _drawn(width, height)

    # It reaches every side of its place.
    assert "#" in key[0] and "#" in key[-1]
    assert any(row.startswith("#") for row in key) and any(row.endswith("#") for row in key)
    # The ring is the same from above and from below, and from both sides.
    across = int(len("..#####..") * height / KEY_SIZE.height + 0.5)
    ring, shaft_and_bit = [row[:across] for row in key], [row[across:] for row in key]
    assert ring == ring[::-1] == [row[::-1] for row in ring]
    # Below the shaft there are two teeth, one as wide as the other, each with a gap at its right.
    below = shaft_and_bit[shaft_and_bit.index("#" * (width - across)) :]
    (teeth,) = {row for row in below if set(row) == {"#", "."}}
    assert re.fullmatch(r"\.*(#+\.+)\1", teeth)
    # The shaft is about a quarter as thick as the key is high, and about in the middle.
    shaft = [at for at, row in enumerate(shaft_and_bit) if row == "#" * (width - across)]
    assert abs(len(shaft) - height / 4) <= 0.5
    assert abs(shaft[0] + shaft[-1] + 1 - height) <= 1
    # The teeth are as long as they are wide, or a half cell off.
    assert abs(below.count(teeth) - re.split(r"\.+", teeth.strip("."))[0].count("#")) <= 1
