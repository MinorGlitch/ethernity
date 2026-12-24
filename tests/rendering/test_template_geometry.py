"""Bounds and mappings of template shapes, checked against plain point sampling."""

from __future__ import annotations

import math
import random

import pytest

from ethernity.render.geometry import (
    BoxFit,
    outline_bounds,
    text_matrix,
    turn_point,
    turned_bounds,
)


def _sampled(outline, count=2000):
    position = outline[0]
    points = [position]
    for segment in outline[1:]:
        if len(segment) == 6:
            controls = (position, segment[:2], segment[2:4], segment[4:])
            for step in range(1, count):
                t = step / count
                weights = ((1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t**3)
                points.append(
                    tuple(
                        sum(w * c[axis] for w, c in zip(weights, controls, strict=True))
                        for axis in (0, 1)
                    )
                )
        position = tuple(segment[-2:])
        points.append(position)
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def test_outline_bounds_follow_the_curve_and_not_its_control_points():
    assert outline_bounds(((0, 0), (0, -8, 10, -8, 10, 0))) == pytest.approx((0, -6, 10, 0))


def test_outline_bounds_match_sampled_curves():
    source = random.Random(7)
    for _ in range(200):
        outline = [(source.uniform(0, 50), source.uniform(0, 50))]
        for _ in range(source.randint(1, 4)):
            size = source.choice((2, 6))
            outline.append(tuple(source.uniform(-20, 70) for _ in range(size)))
        assert outline_bounds(outline) == pytest.approx(_sampled(outline), abs=1e-3)


@pytest.mark.parametrize("size", (40, 300, 10_000, 1e6, 1e20))
def test_outline_bounds_find_the_extreme_of_a_quadratic_curve_at_any_size(size):
    # As a cubic, such a curve has a derivative whose square term is zero but for rounding.
    source = random.Random(11)
    for _ in range(2000):
        start, end = source.uniform(0, 40), source.uniform(0, 40)
        control = source.uniform(-size, size)
        controls = (start + 2 / 3 * (control - start), end + 2 / 3 * (control - end))
        reached = [start, end]
        if not min(start, end) <= control <= max(start, end):
            t = (start - control) / (start - 2 * control + end)
            reached.append((1 - t) ** 2 * start + 2 * t * (1 - t) * control + t * t * end)

        left, _, right, _ = outline_bounds(((start, 0), (controls[0], 0, controls[1], 0, end, 0)))

        assert (left, right) == pytest.approx((min(reached), max(reached)), rel=1e-9, abs=1e-9)


def test_outline_bounds_find_both_turns_of_a_curve_that_starts_at_an_even_slope():
    # The middle term of the derivative is zero: x = 30 t - 30 t^3.
    turn = 1 / math.sqrt(3)
    left, _, right, _ = outline_bounds(((0, 0), (10, 0, 20, 0, 0, 0)))
    assert (left, right) == pytest.approx((0, 30 * turn - 30 * turn**3))


def test_positive_angles_turn_clockwise_on_the_page():
    assert turn_point((11, 5), 90, (10, 5)) == pytest.approx((10, 6))
    assert turn_point((12, 5), -30, (10, 5)) == pytest.approx((10 + math.sqrt(3), 4))
    assert turned_bounds((0, 0, 10, 2), -90, (0, 0)) == pytest.approx((0, -10, 2, 0))
    left, top, right, bottom = turned_bounds((0, 0, 10, 2), 30, (0, 0))
    cosine, sine = math.cos(math.radians(30)), math.sin(math.radians(30))
    assert (left, top) == pytest.approx((-2 * sine, 0))
    assert (right, bottom) == pytest.approx((10 * cosine, 10 * sine + 2 * cosine))


def test_text_matrix_points_down_the_page_for_clockwise_text():
    # PDF coordinates point up, so text that runs down the page has a negative second value.
    assert text_matrix(0) == (1, 0, 0, 1)
    assert text_matrix(90) == pytest.approx((0, -1, 1, 0))


def test_box_fit_fills_the_box_or_keeps_proportions_in_its_center():
    fill = BoxFit.between((10, 20), (20, 10), proportional=False)
    assert fill.points((0, 0, 10, 20, 5, 10)) == (0, 0, 20, 10, 10, 5)
    keep = BoxFit.between((10, 20), (20, 10), proportional=True)
    assert keep.points((0, 0, 10, 20, 5, 10)) == (7.5, 0, 12.5, 10, 10, 5)
