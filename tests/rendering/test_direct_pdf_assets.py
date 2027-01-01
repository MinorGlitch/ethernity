from pathlib import Path

import pytest
from fontTools.ttLib import TTLibError
from pypdf import PdfReader

from ethernity.render.direct_pdf.assets import (
    MATERIAL_SYMBOLS_FAMILY,
    BundledFont,
    DirectPdfAssets,
    packaged_direct_pdf_assets,
)
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import TextStyle


@pytest.mark.parametrize(
    "font", packaged_direct_pdf_assets().fonts, ids=lambda font: f"{font.family}-{font.style}"
)
def test_every_bundled_font_can_be_measured_and_embedded(font, tmp_path) -> None:
    surface = FpdfSurface(page_width_mm=100, page_height_mm=100)
    packaged_direct_pdf_assets().register_fonts(surface)
    style = TextStyle(font.family, 10, style=font.style)
    text = "hub" if font.family == MATERIAL_SYMBOLS_FAMILY else "Backup 123"
    assert surface.measure_text_width(text, style) > 0
    surface.add_page()
    surface.draw_text(10, 20, text, style)
    path = tmp_path / "font.pdf"
    surface.output(path)
    page = PdfReader(path).pages[0]
    assert text in page.extract_text()
    fonts = page["/Resources"]["/Font"]
    assert len(fonts) == 1
    for reference in fonts.values():
        embedded = reference.get_object()
        assert embedded["/Subtype"] == "/Type0"
        descriptor = embedded["/DescendantFonts"][0].get_object()["/FontDescriptor"]
        assert descriptor["/FontFile2"].get_data()


def test_invalid_registered_font_never_falls_back_to_a_core_font(tmp_path) -> None:
    path = tmp_path / "invalid.ttf"
    path.write_bytes(b"invalid font")
    surface = FpdfSurface(page_width_mm=100, page_height_mm=100)
    surface.register_ttf_font("Helvetica", path)
    for _ in range(2):
        with pytest.raises(TTLibError):
            surface.measure_text_width("Backup", TextStyle("Helvetica", 10))


def test_register_fonts_rejects_missing_font_file():
    surface = FpdfSurface(page_width_mm=40, page_height_mm=40)
    assets = DirectPdfAssets(fonts=(BundledFont(family="Missing", path=Path("missing-font.ttf")),))
    with pytest.raises(FileNotFoundError):
        assets.register_fonts(surface)
