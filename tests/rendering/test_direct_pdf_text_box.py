"""Measure and place text in real boxes. The document matrix checks every printed font size."""

import pytest
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

from ethernity.config.paths import DESIGNS_RESOURCE_ROOT
from ethernity.render.direct_pdf.components import TextAlign, TextBox
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitError, TextFitPolicy
from ethernity.render.direct_pdf.types import PdfRect, TextStyle
from ethernity.render.template import LayoutElement, LayoutTextStyle, LineSize

STYLE = TextStyle("Helvetica", 10)


@pytest.fixture
def surface():
    return FpdfSurface(page_width_mm=100, page_height_mm=100)


def test_wrapped_lines_stay_inside_their_box(surface):
    box = TextBox("instructions", "Record all segment labels for this document set.", STYLE)
    plan = box.plan(surface, PdfRect(10, 10, 32, 25))
    assert plan.component_id == "instructions"
    assert len(plan.lines) > 1
    assert not plan.layout.overflow
    assert plan.layout.overflow_line_count == 0
    assert plan.fit.overflow_lines == ()
    assert plan.fit.width_mm <= 32
    assert plan.layout.used_rect.width_mm <= 32
    assert plan.layout.used_rect.height_mm <= 25
    for line in plan.lines:
        assert line.x_mm >= 10 and line.x_mm + line.width_mm <= 42


def test_split_keeps_overflow_lines_out_of_paint_plan(surface):
    box = TextBox(
        "fallback", "AUTH MAIN SECTION CONTINUES ACROSS PAGES", STYLE, policy=TextFitPolicy.SPLIT
    )
    plan = box.plan(surface, PdfRect(0, 0, 18, surface.line_height(STYLE)))
    assert len(plan.lines) == 1
    assert plan.fit.split and plan.layout.overflow
    assert len(plan.fit.overflow_lines) == plan.layout.overflow_line_count > 0


def test_box_must_fit_at_least_one_line(surface):
    box = TextBox("tiny", "Nope", STYLE)
    with pytest.raises(TextFitError, match="text box height cannot fit one line"):
        box.plan(surface, PdfRect(0, 0, 30, 0.1))
    with pytest.raises(ValueError, match="text box width must be positive"):
        box.plan(surface, PdfRect(0, 0, 0, 10))


@pytest.mark.parametrize(
    "text,size,width,height",
    [
        pytest.param("hello", 20, 50, 7, id="too-tall"),
        pytest.param("W", 12, 3, 10, id="too-wide"),
        pytest.param("first\nsecond\nthird", 12, 50, 9, id="line-capacity"),
    ],
)
def test_shrink_recalculates_what_fits_at_each_size(surface, text, size, width, height):
    box = TextBox(
        "label", text, TextStyle("Helvetica", size), policy=TextFitPolicy.SHRINK, min_size_pt=6
    )
    plan = box.plan(surface, PdfRect(0, 0, width, height))
    assert 6 <= plan.fit.style.size_pt < size
    assert plan.fit.width_mm <= width and plan.fit.height_mm <= height
    assert [line.text for line in plan.lines] == text.splitlines()


def test_a_long_word_wraps_before_shrinking(surface):
    box = TextBox(
        "word", "K" * 60, TextStyle("Helvetica", 9), policy=TextFitPolicy.SHRINK, min_size_pt=6
    )
    plan = box.plan(surface, PdfRect(0, 0, 80, 12))
    assert len(plan.lines) == 2
    assert "".join(line.text for line in plan.lines) == "K" * 60
    assert plan.fit.style.size_pt == 9
    with pytest.raises(TextFitError, match="text cannot shrink enough to fit"):
        box.plan(surface, PdfRect(0, 0, 80, 5))


def test_text_must_fit_even_at_the_exact_shrink_limit(surface):
    text = "W" * 20
    width = surface.measure_text_width(text, TextStyle("Helvetica", 6))
    box = TextBox(
        "label",
        text,
        TextStyle("Helvetica", 6.4),
        policy=TextFitPolicy.SHRINK,
        min_size_pt=6,
        max_lines=1,
    )
    assert box.plan(surface, PdfRect(0, 0, width, 10)).layout.font_size_pt == 6
    with pytest.raises(TextFitError, match="cannot shrink enough"):
        box.plan(surface, PdfRect(0, 0, width - 0.1, 10))
    with pytest.raises(TextFitError, match="single character"):
        TextBox("tiny", "A", STYLE).plan(surface, PdfRect(0, 0, 0.1, 10))


def test_descender_ink_is_contained_and_recorded_in_layout(surface):
    font_path = DESIGNS_RESOURCE_ROOT / "_shared/assets/fonts/RobotoMono-Regular.ttf"
    surface.register_ttf_font("Roboto Mono", font_path)
    style = TextStyle("Roboto Mono", 12)
    rect = PdfRect(10, 10, 40, 5)
    plan = TextBox("descenders", "gypq", style, line_height_multiplier=1).plan(surface, rect)
    with TTFont(font_path) as font:
        glyphs = font.getGlyphSet()
        pens = []
        for character in "gypq":
            pen = BoundsPen(glyphs)
            glyphs[font.getBestCmap()[ord(character)]].draw(pen)
            pens.append(pen)
        scale = style.size_pt * 25.4 / 72 / font["head"].unitsPerEm
        top = plan.lines[0].baseline_y_mm - max(pen.bounds[3] for pen in pens) * scale
        bottom = plan.lines[0].baseline_y_mm - min(pen.bounds[1] for pen in pens) * scale
    assert rect.y_mm <= top < bottom <= rect.bottom_mm
    assert plan.layout.used_rect.y_mm == pytest.approx(top, abs=1e-7)
    assert plan.layout.used_rect.bottom_mm == pytest.approx(bottom, abs=1e-7)


def test_six_points_is_the_floor_for_both_style_and_shrink_minimum(surface):
    with pytest.raises(ValueError, match="style size must be at least 6.0 points"):
        TextBox("style", "Too small", TextStyle("Helvetica", 5.99))
    with pytest.raises(ValueError, match="minimum size must be at least 6.0 points"):
        TextBox(
            "minimum",
            "Too small after shrinking",
            STYLE,
            policy=TextFitPolicy.SHRINK,
            min_size_pt=5.99,
        )
    box = TextBox(
        "label",
        "Readable boundary",
        TextStyle("Helvetica", 6),
        policy=TextFitPolicy.SHRINK,
        min_size_pt=6,
    )
    assert box.plan(surface, PdfRect(0, 0, 40, 10)).layout.font_size_pt == 6


def test_template_settings_cannot_bypass_the_six_point_floor(subtests):
    for model, defaults, fields in (
        (LayoutTextStyle, {"family": "Courier", "color": "#000000"}, ("size_pt",)),
        (
            LayoutElement,
            {"key": "label", "kind": "text", "text": "Hi", "style": "title"},
            ("font_size", "min_size"),
        ),
        (LineSize, {}, ("font_size", "title_size")),
    ):
        for field in fields:
            with subtests.test(model=model.__name__, field=field):
                model.model_validate({**defaults, field: 6.0})
                with pytest.raises(ValueError, match=field):
                    model.model_validate({**defaults, field: 5.99})


@pytest.mark.parametrize("align,share", [(TextAlign.CENTER, 0.5), (TextAlign.RIGHT, 1)])
def test_aligned_line_reports_its_actual_used_width(surface, align, share):
    rect = PdfRect(10, 10, 60, 20)
    box = TextBox("aligned", "Label", STYLE, policy=TextFitPolicy.FAIL, align=align)
    plan = box.plan(surface, rect)
    (line,) = plan.lines
    assert line.width_mm < rect.width_mm
    assert line.x_mm == pytest.approx(rect.x_mm + share * (rect.width_mm - line.width_mm), abs=1e-7)
    assert plan.layout.used_rect.x_mm == pytest.approx(line.x_mm, abs=1e-7)
    assert plan.layout.used_rect.right_mm == pytest.approx(line.x_mm + line.width_mm, abs=1e-7)
