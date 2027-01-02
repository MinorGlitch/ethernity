from io import BytesIO
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont, TTLibError
from pypdf import PdfReader

from ethernity.render.direct_pdf.assets import (
    BundledFont,
    DirectPdfAssets,
    packaged_direct_pdf_assets,
)
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import TextStyle


@pytest.mark.parametrize(
    ("family", "style", "face"),
    (
        ("Helvetica", "", "NimbusSans-Regular"),
        ("Helvetica", "B", "NimbusSans-Bold"),
        ("Courier", "", "NimbusMonoPS-Regular"),
        ("Courier", "B", "NimbusMonoPS-Bold"),
        ("Times", "B", "NimbusRoman-Bold"),
        ("Material Symbols Outlined", "", "MaterialSymbolsOutlined-Regular"),
        ("Public Sans", "", "PublicSans-Regular"),
        ("Public Sans", "B", "PublicSans-Black"),
        ("Roboto Mono", "", "RobotoMono-Regular"),
        ("Roboto Mono", "B", "RobotoMono-Bold"),
    ),
)
def test_template_font_embeds_the_expected_face(family, style, face, tmp_path) -> None:
    surface = FpdfSurface(page_width_mm=100, page_height_mm=100)
    packaged_direct_pdf_assets().register_fonts(surface)
    font = TextStyle(family, 10, style=style)
    text = "hub" if family == "Material Symbols Outlined" else "Backup 123"
    assert surface.measure_text_width(text, font) > 0
    surface.add_page()
    surface.draw_text(10, 20, text, font)
    path = tmp_path / "font.pdf"
    surface.output(path)
    page = PdfReader(path).pages[0]
    assert text in page.extract_text()
    (reference,) = page["/Resources"]["/Font"].values()
    embedded = reference.get_object()
    assert embedded["/Subtype"] == "/Type0"
    descriptor = embedded["/DescendantFonts"][0].get_object()["/FontDescriptor"]
    with TTFont(BytesIO(descriptor["/FontFile2"].get_data())) as subset:
        assert subset["name"].getDebugName(6) == face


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
