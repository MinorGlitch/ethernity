from __future__ import annotations

import unittest

from hypothesis import given, strategies as st

from ethernity.render.direct_pdf.responsive_layout import (
    GridPolicy,
    NoRoomForGrid,
    resolve_grid,
)
from ethernity.render.direct_pdf.types import PdfRect


class TestDirectPdfResponsiveLayout(unittest.TestCase):
    def test_grid_has_as_many_items_as_fit_at_the_smallest_size(self) -> None:
        grid = resolve_grid(
            PdfRect(10.0, 20.0, 182.0, 225.0),
            GridPolicy(
                largest_item_width_mm=58.0,
                largest_item_height_mm=58.0,
                smallest_item_width_mm=42.0,
                smallest_item_height_mm=42.0,
                column_gap_mm=3.0,
                row_gap_mm=3.0,
            ),
        )

        self.assertEqual((grid.columns, grid.rows, grid.capacity), (4, 5, 20))
        self.assertAlmostEqual(grid.item_width_mm, 43.25)
        self.assertAlmostEqual(grid.item_height_mm, 42.6)

    def test_an_item_is_never_larger_than_its_largest_size(self) -> None:
        grid = resolve_grid(
            PdfRect(0.0, 0.0, 182.0, 234.0),
            GridPolicy(
                largest_item_width_mm=58.4,
                largest_item_height_mm=57.0,
                smallest_item_width_mm=58.0,
                smallest_item_height_mm=53.5,
                column_gap_mm=3.4,
                row_gap_mm=2.0,
            ),
        )

        self.assertEqual((grid.columns, grid.rows), (3, 4))
        self.assertEqual((grid.item_width_mm, grid.item_height_mm), (58.4, 57.0))

    def test_a_share_that_is_the_largest_size_but_for_its_last_bits_is_the_largest_size(
        self,
    ) -> None:
        policy = GridPolicy(
            largest_item_width_mm=57.1666666667,
            largest_item_height_mm=65.0,
            smallest_item_width_mm=57.0,
            smallest_item_height_mm=61.0,
            column_gap_mm=4.25,
            row_gap_mm=4.25,
        )

        grid = resolve_grid(PdfRect(15.0, 56.0, 180.0, 203.5), policy)

        self.assertEqual((grid.columns, grid.rows), (3, 3))
        self.assertEqual(grid.item_width_mm, 57.1666666667)

    def test_a_room_that_holds_no_item_at_its_smallest_size_is_refused(self) -> None:
        policy = GridPolicy(
            largest_item_width_mm=90.0,
            largest_item_height_mm=90.0,
            smallest_item_width_mm=90.0,
            smallest_item_height_mm=90.0,
        )

        with self.assertRaisesRegex(
            NoRoomForGrid, r"a room of 80\.0 x 120\.0 mm holds no item of 90\.0 x 90\.0 mm"
        ):
            resolve_grid(PdfRect(0.0, 0.0, 80.0, 120.0), policy)
        with self.assertRaises(NoRoomForGrid):
            resolve_grid(PdfRect(0.0, 0.0, 120.0, 89.9), policy)

        self.assertEqual(resolve_grid(PdfRect(0.0, 0.0, 90.0, 90.0), policy).capacity, 1)

    def test_grid_places_partial_rows_without_assuming_a_page_name(self) -> None:
        grid = resolve_grid(
            PdfRect(10.0, 20.0, 180.0, 220.0),
            GridPolicy(
                largest_item_width_mm=50.0,
                largest_item_height_mm=50.0,
                smallest_item_width_mm=50.0,
                smallest_item_height_mm=50.0,
                column_gap_mm=4.0,
                row_gap_mm=4.0,
                horizontal_distribution="space_between",
                vertical_distribution="center",
            ),
        )

        rects = grid.item_rects(5)

        self.assertEqual((grid.columns, grid.rows), (3, 4))
        self.assertEqual(len(rects), 5)
        self.assertAlmostEqual(rects[0].x_mm, 10.0)
        self.assertAlmostEqual(rects[2].right_mm, 190.0)
        self.assertAlmostEqual(rects[3].x_mm, 10.0)
        self.assertAlmostEqual(rects[4].right_mm, 190.0)
        self.assertGreater(rects[0].y_mm, 20.0)
        self.assertLess(rects[-1].bottom_mm, 240.0)

    def test_grid_rejects_more_items_than_measured_capacity(self) -> None:
        grid = resolve_grid(
            PdfRect(0.0, 0.0, 100.0, 100.0),
            GridPolicy(
                largest_item_width_mm=45.0,
                largest_item_height_mm=45.0,
                smallest_item_width_mm=40.0,
                smallest_item_height_mm=40.0,
            ),
        )

        self.assertEqual(grid.capacity, 4)
        with self.assertRaisesRegex(ValueError, "exceeds resolved grid capacity"):
            grid.item_rects(5)

    def test_a_policy_with_a_size_that_is_no_length_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "smallest_item_width_mm must be finite"):
            GridPolicy(58.0, 58.0, 0.0, 40.0)
        with self.assertRaisesRegex(ValueError, "row_gap_mm must be finite and non-negative"):
            GridPolicy(58.0, 58.0, 40.0, 40.0, row_gap_mm=-1.0)

    @given(
        width_mm=st.floats(
            min_value=90.0,
            max_value=400.0,
            allow_nan=False,
            allow_infinity=False,
        ),
        height_mm=st.floats(
            min_value=90.0,
            max_value=500.0,
            allow_nan=False,
            allow_infinity=False,
        ),
    )
    def test_resolved_grid_never_places_items_outside_arbitrary_container(
        self,
        width_mm: float,
        height_mm: float,
    ) -> None:
        container = PdfRect(7.0, 11.0, width_mm, height_mm)
        grid = resolve_grid(
            container,
            GridPolicy(
                largest_item_width_mm=58.0,
                largest_item_height_mm=58.0,
                smallest_item_width_mm=40.0,
                smallest_item_height_mm=40.0,
                column_gap_mm=2.0,
                row_gap_mm=2.0,
                horizontal_distribution="space_between",
                vertical_distribution="space_between",
            ),
        )

        rects = grid.item_rects(grid.capacity, reserve_all_rows=True)

        for rect in rects:
            self.assertGreaterEqual(rect.width_mm, 40.0)
            self.assertGreaterEqual(rect.height_mm, 40.0)
            self.assertLessEqual(rect.width_mm, 58.0)
            self.assertLessEqual(rect.height_mm, 58.0)
            self.assertGreaterEqual(rect.x_mm, container.x_mm - 0.01)
            self.assertGreaterEqual(rect.y_mm, container.y_mm - 0.01)
            self.assertLessEqual(rect.right_mm, container.right_mm + 0.01)
            self.assertLessEqual(rect.bottom_mm, container.bottom_mm + 0.01)
        for index, first in enumerate(rects):
            for second in rects[index + 1 :]:
                separated = (
                    first.right_mm <= second.x_mm + 0.01
                    or second.right_mm <= first.x_mm + 0.01
                    or first.bottom_mm <= second.y_mm + 0.01
                    or second.bottom_mm <= first.y_mm + 0.01
                )
                self.assertTrue(separated)


if __name__ == "__main__":
    unittest.main()
