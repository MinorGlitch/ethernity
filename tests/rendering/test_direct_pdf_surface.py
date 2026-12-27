import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from pypdf import PdfReader

from ethernity.render.direct_pdf.assets import PUBLIC_SANS_FAMILY, packaged_direct_pdf_assets
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle


class TestDirectPdfSurface(unittest.TestCase):
    def test_color_rejects_out_of_range_channels(self) -> None:
        with self.assertRaisesRegex(ValueError, "red must be between 0 and 255"):
            PdfColor(256, 0, 0)

    def test_rect_rejects_negative_size(self) -> None:
        with self.assertRaisesRegex(ValueError, "width_mm must be non-negative"):
            PdfRect(0, 0, -1, 1)

    def test_core_font_measurement_and_line_height(self) -> None:
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        style = TextStyle(family="Helvetica", size_pt=10)

        self.assertGreater(surface.measure_text_width("Ethernity", style), 0)
        self.assertGreater(surface.line_height(style), 0)

    def test_text_style_character_spacing_changes_measurement(self) -> None:
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        compact = TextStyle(family="Helvetica", size_pt=10)
        tracked = TextStyle(family="Helvetica", size_pt=10, char_spacing_pt=0.25)

        self.assertAlmostEqual(
            surface.measure_text_width("ETERNITY", tracked)
            - surface.measure_text_width("ETERNITY", compact),
            8 * 0.25 * 25.4 / 72,
        )

    def test_a_text_is_measured_once_for_each_style_until_it_is_forgotten(self) -> None:
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        small = TextStyle(family="Helvetica", size_pt=10)
        large = TextStyle(family="Helvetica", size_pt=20)
        with mock.patch.object(
            surface._pdf, "get_string_width", wraps=surface._pdf.get_string_width
        ) as measured:
            width = surface.measure_text_width("ETERNITY", small)
            self.assertAlmostEqual(surface.measure_text_width("ETERNITY", large), 2 * width)
            self.assertEqual(surface.measure_text_width("ETERNITY", small), width)
            self.assertEqual(measured.call_count, 2)

            surface.forget_measurements()
            self.assertEqual(surface.measure_text_width("ETERNITY", small), width)
            self.assertEqual(measured.call_count, 3)

    def test_a_registered_font_replaces_what_was_measured_with_the_standard_one(self) -> None:
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        style = TextStyle(family="Courier", size_pt=10)
        standard = surface.measure_text_width("iiii", style)

        proportional = next(
            font.path
            for font in packaged_direct_pdf_assets().fonts
            if font.family == PUBLIC_SANS_FAMILY
        )
        surface.register_ttf_font("Courier", proportional)

        self.assertLess(surface.measure_text_width("iiii", style), standard)

    def test_character_spacing_is_painted_in_points(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "spacing.pdf"
            surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
            surface.add_page()
            surface.draw_text(10, 20, "AB", TextStyle("Helvetica", 10, char_spacing_pt=1.0))
            surface.output(path)
            self.assertIn(b"1.00 Tc", PdfReader(path).pages[0].get_contents().get_data())

    def test_text_is_tagged_in_paint_order(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "tagged.pdf"
            surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
            style = TextStyle("Helvetica", 10)
            for count in (3, 2):
                surface.add_page()
                for index in range(count):
                    surface.draw_text(10 + 20 * index, 20, f"text {index}", style)
            surface.output(path)

            reader = PdfReader(path)
            root = reader.root_object
            self.assertTrue(root["/MarkInfo"]["/Marked"])
            elements = [kid.get_object() for kid in root["/StructTreeRoot"]["/K"][0]["/K"]]
            pages = [reader.get_page_number(element["/Pg"]) for element in elements]
            self.assertEqual(pages, [0, 1])
            self.assertEqual([list(element["/K"]) for element in elements], [[0, 1, 2], [0, 1]])
            parents = root["/StructTreeRoot"]["/ParentTree"]["/Nums"]
            self.assertEqual([len(parents[index]) for index in (1, 3)], [3, 2])
            for page, count in zip(reader.pages, (3, 2), strict=True):
                content = page.get_contents().get_data()
                self.assertEqual(content.count(b"BDC"), count)
                self.assertEqual(content.count(b"EMC"), count)

    def test_turned_text_is_tagged_in_paint_order_with_upright_text(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "turned.pdf"
            surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
            style = TextStyle("Helvetica", 10)
            surface.add_page()
            surface.draw_text(10, 20, "upright", style)
            surface.draw_turned_text(40, 20, "turned", style, 90)
            surface.draw_text(10, 40, "last", style)
            surface.output(path)

            reader = PdfReader(path)
            (element,) = reader.root_object["/StructTreeRoot"]["/K"][0]["/K"]
            self.assertEqual(list(element.get_object()["/K"]), [0, 1, 2])
            content = reader.pages[0].get_contents().get_data().decode("latin-1")
            tagged = re.findall(r"/P <</MCID (\d)>> BDC(.*?)EMC", content, flags=re.S)
            self.assertEqual([number for number, _ in tagged], ["0", "1", "2"])
            self.assertEqual(["Tm" in drawn for _, drawn in tagged], [False, True, False])
            shown = [len(re.findall(r"\) Tj|\] TJ|> Tj", drawn)) for _, drawn in tagged]
            self.assertEqual(shown, [1, 1, 1])


if __name__ == "__main__":
    unittest.main()
