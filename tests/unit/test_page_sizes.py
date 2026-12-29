from __future__ import annotations

import unittest
from dataclasses import replace

from ethernity.page_sizes import (
    DEFAULT_PAPER_SIZE_NAME,
    PAPER_SIZES,
    PaperSize,
    is_registered_paper_size,
    paper_size_display_name,
    paper_size_names,
    registered_paper,
    resolve_paper_size,
    written_paper_size,
)


class TestPageSizes(unittest.TestCase):
    def test_registry_is_stable_and_case_insensitive_at_resolution_boundary(self) -> None:
        self.assertEqual(paper_size_names(), ("A4", "LETTER", "A5"))
        self.assertEqual(DEFAULT_PAPER_SIZE_NAME, "A4")
        self.assertEqual(resolve_paper_size(" letter ").name, "LETTER")
        self.assertEqual(paper_size_display_name("letter"), "Letter")
        self.assertTrue(is_registered_paper_size("a4"))

    def test_each_size_is_written_in_the_unit_it_is_sold_by(self) -> None:
        self.assertEqual(written_paper_size("A4"), ("210", "297", "mm"))
        self.assertEqual(written_paper_size("letter"), ("8.5", "11", "in"))
        self.assertEqual(written_paper_size("A5"), ("148", "210", "mm"))

    def test_unknown_size_reports_the_registry(self) -> None:
        with self.assertRaisesRegex(ValueError, "registered paper sizes: A4, LETTER"):
            resolve_paper_size("LEGAL")

    def test_only_a_paper_that_equals_the_registered_one_is_taken(self) -> None:
        for name, paper in PAPER_SIZES.items():
            with self.subTest(paper=name):
                self.assertIs(registered_paper(replace(paper)), paper)

                others = (
                    replace(paper, name="OTHER"),
                    replace(paper, width_mm=paper.width_mm + 0.001),
                    replace(paper, height_mm=paper.height_mm - 0.001),
                    replace(paper, display_name="Other"),
                    replace(paper, unit="mm" if paper.unit == "in" else "in"),
                )
                for other in others:
                    with self.assertRaisesRegex(ValueError, "not a registered paper size"):
                        registered_paper(other)

    def test_paper_size_requires_normalized_name_and_physical_dimensions(self) -> None:
        with self.assertRaisesRegex(ValueError, "normalized uppercase"):
            PaperSize("legal", "Legal", 215.9, 355.6)
        with self.assertRaisesRegex(ValueError, "whitespace-free"):
            PaperSize("US LEGAL", "US Legal", 215.9, 355.6)
        with self.assertRaisesRegex(ValueError, "display_name must be non-empty"):
            PaperSize("LEGAL", " ", 215.9, 355.6)
        with self.assertRaisesRegex(ValueError, "finite and positive"):
            PaperSize("LEGAL", "Legal", 215.9, 0.0)
        with self.assertRaisesRegex(ValueError, "portrait geometry"):
            PaperSize("LEGAL", "Legal", 355.6, 215.9)


if __name__ == "__main__":
    unittest.main()
