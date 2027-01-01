"""Private text, font changes and the copy order of upright and turned PDF text."""

import weakref
from contextlib import closing

import pypdfium2 as pdfium
import pytest
from pypdf import PdfReader

from ethernity.render.direct_pdf.assets import PUBLIC_SANS_FAMILY, packaged_direct_pdf_assets
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import TextStyle


@pytest.fixture
def surface():
    with closing(FpdfSurface(page_width_mm=80, page_height_mm=60)) as surface:
        yield surface


def test_forgotten_measurements_release_private_text(surface):
    class PrivateText(str):
        pass

    words = PrivateText("private recovery words")
    reference = weakref.ref(words)
    style = TextStyle("Helvetica", 10)
    surface.measure_text_width(words, style)
    surface.text_ink_metrics(words, style)
    del words
    surface.forget_measurements()
    assert reference() is None


def test_registered_font_replaces_the_standard_measurement(surface):
    style = TextStyle("Courier", 10)
    standard = surface.measure_text_width("iiii", style)
    proportional = next(
        font.path
        for font in packaged_direct_pdf_assets().fonts
        if font.family == PUBLIC_SANS_FAMILY
    )
    surface.register_ttf_font("Courier", proportional)
    assert surface.measure_text_width("iiii", style) < standard


def test_character_spacing_in_the_pdf_matches_measurement(surface, tmp_path):
    path = tmp_path / "spacing.pdf"
    plain = TextStyle("Helvetica", 10)
    spaced = TextStyle("Helvetica", 10, char_spacing_pt=1)
    for style in (plain, spaced):
        surface.add_page()
        surface.draw_text(10, 20, "AB", style)
    measured = surface.measure_text_width("AB", spaced) - surface.measure_text_width("AB", plain)
    surface.output(path)
    assert measured == pytest.approx(2 * 25.4 / 72)
    with pdfium.PdfDocument(path) as pdf:
        starts = [page.get_textpage().get_charbox(1)[0] for page in pdf]
    assert starts[1] - starts[0] == pytest.approx(1, abs=0.01)


def test_pdf_tags_keep_text_in_reading_order_across_pages(surface, tmp_path):
    path = tmp_path / "tagged.pdf"
    style = TextStyle("Helvetica", 10)
    surface.add_page()
    surface.draw_text(10, 20, "upright", style)
    surface.draw_turned_text(40, 20, "turned", style, 90)
    surface.draw_text(10, 40, "last", style)
    surface.add_page()
    surface.draw_text(10, 20, "next", style)
    surface.output(path)

    reader = PdfReader(path)
    root = reader.root_object
    assert root["/MarkInfo"]["/Marked"]
    elements = [kid.get_object() for kid in root["/StructTreeRoot"]["/K"][0]["/K"]]
    assert [reader.get_page_number(element["/Pg"]) for element in elements] == [0, 1]
    assert [list(element["/K"]) for element in elements] == [[0, 1, 2], [0]]
    assert reader.pages[0].extract_text().split() == ["upright", "turned", "last"]
