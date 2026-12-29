# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.designs import (
    PageGeometrySupport,
    load_design_definition,
    supported_paper_size_names,
)
from tests.support.samples import A4, A5, DESIGNS, LETTER


def _write_definition(directory: Path, payload: dict[str, object]) -> None:
    (directory / "style.json").write_text("{}", encoding="utf-8")
    (directory / "design.json").write_text(json.dumps(payload), encoding="utf-8")


def _page_support(*doc_types: str) -> dict[str, object]:
    return {
        doc_type: {"minimum_width_mm": 190.0, "minimum_height_mm": 260.0} for doc_type in doc_types
    }


class TestRenderDesigns(unittest.TestCase):
    def test_load_design_definition_normalizes_name_and_doc_types(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            _write_definition(
                directory,
                {
                    "schema_version": 2,
                    "name": "Custom",
                    "style": "style.json",
                    "documents": ["MAIN", "recovery"],
                    "page_support": _page_support("MAIN", "recovery"),
                },
            )

            definition = load_design_definition(directory)

            self.assertEqual(definition.name, "custom")
            self.assertEqual(definition.style_path, (directory / "style.json").resolve())
            self.assertEqual(definition.documents, frozenset({"main", "recovery"}))
            self.assertTrue(definition.supports_doc_type("MAIN"))
            support = definition.page_support_for("MAIN")
            self.assertEqual(support.minimum_width_mm, 190.0)
            self.assertEqual(support.minimum_height_mm, 260.0)
            self.assertTrue(definition.supports_page_size("main", A4))
            self.assertFalse(definition.supports_page_size("main", A5))
            with self.assertRaisesRegex(ValueError, "outside the supported dimensions"):
                definition.require_page_size("main", A5)

    def test_smallest_page_is_held_to_the_edge_on_each_side(self) -> None:
        # Letter is lower than A4, and A4 is narrower than Letter.
        for smallest in (A4, LETTER):
            with self.subTest(smallest=smallest.name):
                support = PageGeometrySupport(smallest.width_mm, smallest.height_mm)

                papers = [name for name, paper in PAPER_SIZES.items() if support.supports(paper)]

                self.assertEqual(papers, [smallest.name])

    def test_load_design_definition_rejects_unknown_keys(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            _write_definition(
                directory,
                {
                    "schema_version": 2,
                    "name": "custom",
                    "style": "style.json",
                    "documents": ["main"],
                    "page_support": _page_support("main"),
                    "extra": True,
                },
            )

            with self.assertRaisesRegex(ValueError, "unknown design definition key"):
                load_design_definition(directory)

    def test_load_design_definition_rejects_unknown_doc_type(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            _write_definition(
                directory,
                {
                    "schema_version": 2,
                    "name": "custom",
                    "style": "style.json",
                    "documents": ["poster"],
                    "page_support": _page_support("poster"),
                },
            )

            with self.assertRaisesRegex(ValueError, "unknown document type 'poster'"):
                load_design_definition(directory)

    def test_load_design_definition_requires_page_support_for_every_document(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            _write_definition(
                directory,
                {
                    "schema_version": 2,
                    "name": "custom",
                    "style": "style.json",
                    "documents": ["main", "recovery"],
                    "page_support": _page_support("main"),
                },
            )

            with self.assertRaisesRegex(ValueError, "page_support must match.*missing=recovery"):
                load_design_definition(directory)

    def test_load_design_definition_rejects_non_physical_page_support(self) -> None:
        with TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            _write_definition(
                directory,
                {
                    "schema_version": 2,
                    "name": "custom",
                    "style": "style.json",
                    "documents": ["main"],
                    "page_support": {"main": {"minimum_width_mm": 0, "minimum_height_mm": 260.0}},
                },
            )

            with self.assertRaisesRegex(ValueError, "page_support"):
                load_design_definition(directory)

    def test_every_builtin_design_advertises_current_registered_sizes(self) -> None:
        for design_name in DESIGNS:
            with self.subTest(design_name=design_name):
                self.assertEqual(
                    supported_paper_size_names(design_name),
                    ("A4", "LETTER", "A5"),
                )


if __name__ == "__main__":
    unittest.main()
