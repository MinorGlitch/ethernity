"""Bounds and mappings of template shapes."""

from __future__ import annotations

import math
import random

import pytest

from ethernity.render.geometry import BoxFit, outline_bounds, text_matrix


def test_outline_bounds_include_both_turns_of_each_curve_after_a_line():
    # f(t) = 100t^3 - 150t^2 + 48t reaches +4.4 and -6.4 at t = 1/5 and 4/5.
    # The first curve has x = 1 + f(t), the second y = 3 - f(t).
    outline = ((0, 1), (1, 0), (17, 1, -17, 2, -1, 3), (-1, -13, 0, 21, 0, 5))
    assert outline_bounds(outline) == pytest.approx((-5.4, -1.4, 5.4, 9.4))


@pytest.mark.parametrize("size", (40, 10_000))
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


def test_outline_bounds_find_the_turn_of_a_curve_that_starts_at_an_even_slope():
    # The middle term of the derivative is zero: x = 30 t - 30 t^3.
    turn = 1 / math.sqrt(3)
    left, _, right, _ = outline_bounds(((0, 0), (10, 0, 20, 0, 0, 0)))
    assert (left, right) == pytest.approx((0, 30 * turn - 30 * turn**3))


def test_text_matrix_points_down_the_page_for_clockwise_text():
    # PDF coordinates point up, so text that runs down the page has a negative second value.
    assert text_matrix(0) == (1, 0, 0, 1)
    assert text_matrix(90) == pytest.approx((0, -1, 1, 0))


def test_box_fit_fills_the_box_or_keeps_proportions_in_its_center():
    fill = BoxFit.between((10, 20), (20, 10), proportional=False)
    assert fill.points((0, 0, 10, 20, 5, 10)) == (0, 0, 20, 10, 10, 5)
    keep = BoxFit.between((10, 20), (20, 10), proportional=True)
    assert keep.points((0, 0, 10, 20, 5, 10)) == (7.5, 0, 12.5, 10, 10, 5)
