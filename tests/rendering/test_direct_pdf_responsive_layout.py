"""The grid uses real dimensions, including fractional millimetres."""

from itertools import pairwise

import pytest
from hypothesis import given, strategies as st

from ethernity.render.direct_pdf.responsive_layout import GridPolicy, NoRoomForGrid, resolve_grid
from ethernity.render.direct_pdf.types import PdfRect


def test_fill_the_grid_at_the_smallest_size_then_share_the_remaining_space():
    policy = GridPolicy(58, 58, 42, 42, column_gap_mm=3, row_gap_mm=3)
    grid = resolve_grid(PdfRect(10, 20, 182, 225), policy)
    assert (grid.columns, grid.rows, grid.capacity) == (4, 5, 20)
    assert (grid.item_width_mm, grid.item_height_mm) == pytest.approx((43.25, 42.6), abs=1e-7)


def test_items_stop_growing_at_the_declared_maximum():
    policy = GridPolicy(58.4, 57, 58, 53.5, column_gap_mm=3.4, row_gap_mm=2)
    grid = resolve_grid(PdfRect(0, 0, 182, 234), policy)
    assert (grid.columns, grid.rows) == (3, 4)
    assert (grid.item_width_mm, grid.item_height_mm) == (58.4, 57)
    # A share just below the maximum due to rounding gets the exact maximum.
    policy = GridPolicy(57.1666666667, 65, 57, 61, column_gap_mm=4.25, row_gap_mm=4.25)
    grid = resolve_grid(PdfRect(15, 56, 180, 203.5), policy)
    assert (grid.columns, grid.rows) == (3, 3)
    assert grid.item_width_mm == 57.1666666667


def test_a_room_needs_space_for_at_least_one_item():
    policy = GridPolicy(90, 90, 90, 90)
    with pytest.raises(
        NoRoomForGrid, match=r"a room of 80\.0 x 120\.0 mm holds no item of 90\.0 x 90\.0 mm"
    ):
        resolve_grid(PdfRect(0, 0, 80, 120), policy)
    with pytest.raises(NoRoomForGrid):
        resolve_grid(PdfRect(0, 0, 120, 89.9), policy)
    assert resolve_grid(PdfRect(0, 0, 90, 90), policy).capacity == 1


def test_partial_rows_span_their_container_and_center_vertically():
    policy = GridPolicy(
        50,
        50,
        50,
        50,
        4,
        4,
        horizontal_distribution="space_between",
        vertical_distribution="center",
    )
    grid = resolve_grid(PdfRect(10, 20, 180, 220), policy)
    assert (grid.columns, grid.rows) == (3, 4)
    first, _, last, lower_left, lower_right = grid.item_rects(5)
    assert first.x_mm == lower_left.x_mm == 10
    assert last.right_mm == lower_right.right_mm == 190
    assert first.y_mm > 20 and lower_right.bottom_mm < 240


def test_grid_refuses_more_items_than_fit():
    grid = resolve_grid(PdfRect(0, 0, 100, 100), GridPolicy(45, 45, 40, 40))
    assert grid.capacity == 4
    with pytest.raises(ValueError, match="exceeds resolved grid capacity"):
        grid.item_rects(5)


def test_invalid_sizes_and_negative_spacing_are_refused():
    with pytest.raises(ValueError, match="smallest_item_width_mm must be finite"):
        GridPolicy(58, 58, 0, 40)
    with pytest.raises(ValueError, match="row_gap_mm must be finite and non-negative"):
        GridPolicy(58, 58, 40, 40, row_gap_mm=-1)


@given(st.floats(90, 400), st.floats(90, 500))
def test_grid_capacity_fits_without_overlap_in_arbitrary_containers(width, height):
    room = PdfRect(7, 11, width, height)
    policy = GridPolicy(
        58,
        58,
        40,
        40,
        2,
        2,
        horizontal_distribution="space_between",
        vertical_distribution="space_between",
    )
    grid = resolve_grid(room, policy)
    rects = grid.item_rects(grid.capacity, reserve_all_rows=True)
    assert len(rects) == grid.columns * grid.rows
    # Every row is separated from the one above, and every item from its left neighbour.
    bottom = room.y_mm
    for start in range(0, len(rects), grid.columns):
        row = rects[start : start + grid.columns]
        for item in row:
            assert 40 <= item.width_mm <= 58 and 40 <= item.height_mm <= 58
            assert room.x_mm - 0.01 <= item.x_mm and item.right_mm <= room.right_mm + 0.01
            assert bottom - 0.01 <= item.y_mm and item.bottom_mm <= room.bottom_mm + 0.01
        for left, right in pairwise(row):
            assert left.right_mm <= right.x_mm + 0.01
        bottom = max(item.bottom_mm for item in row)
