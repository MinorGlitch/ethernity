"""Text elements with an angle."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from functools import partial

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.direct_pdf.artwork import Artwork, place_elements
from ethernity.render.direct_pdf.assets import packaged_direct_pdf_assets
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle
from ethernity.render.errors import RenderValidationError
from ethernity.render.template import LayoutElement
from ethernity.render.validation import validate_rendered_pdf_document
from tests.rendering.external_design import (
    A4,
    LETTER,
    QR,
    edges,
    ink_outside,
    load_elements,
    plan_elements,
    render_elements,
    write_design,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

ANGLES = (-90, -37, 30, 90, 180)


def label(angle=30, *, box=(80, 60, 60, 12), **settings):
    text = {} if "runs" in settings else {"text": "Turned Quay"}
    element = {"key": "spine", "kind": "text", "box": list(box), "style": "body", "angle": angle}
    return element | text | settings


def start(piece):
    return piece.x_mm, piece.baseline_y_mm


def turned(point, angle, pivot):
    """Turn a point without the code under test: a positive angle turns right into down."""
    distance = math.dist(point, pivot)
    bearing = math.atan2(point[1] - pivot[1], point[0] - pivot[0]) + math.radians(angle)
    return pivot[0] + distance * math.cos(bearing), pivot[1] + distance * math.sin(bearing)


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (label(float("nan")), "angle"),
        (label(361), "angle"),
        (label("{doc_id}"), "angle"),
        (label(0, pivot=[5, 5]), "pivot needs an angle"),
        (label(pivot=[5]), "pivot"),
        (label(pivot=[5, float("inf")]), "pivot"),
        ({**label(), "kind": "panel", "fill": "#ffffff"}, "only a text element has an angle"),
        (label(after="code"), "cannot follow another element"),
        (label(text="{payload}"), "fallback line cannot be turned"),
        (label(text="{number:02d}."), "fallback line cannot be turned"),
        (label(box=(80, 60, 0, 12)), "a box with a width and a height"),
        (label(style="loud"), "unknown text style: loud"),
    ),
)
def test_impossible_angle_is_rejected_when_the_design_loads(tmp_path, element, message):
    with pytest.raises(ValueError, match=message) as caught:
        load_elements(tmp_path, QR, element)
    assert "element 'spine'" in str(caught.value)


def test_turned_text_writes_its_own_matrix_color_and_font(tmp_path):
    surface = FpdfSurface(page_width_mm=72 * 25.4 / 72, page_height_mm=144 * 25.4 / 72)
    packaged_direct_pdf_assets().register_fonts(surface)
    surface.add_page()
    point = 25.4 / 72
    style = TextStyle("Helvetica", 9, color=PdfColor(255, 0, 51))
    surface.draw_turned_text(10 * point, 44 * point, "A", style, 30)
    surface.output(tmp_path / "turned.pdf")
    content = PdfReader(tmp_path / "turned.pdf").pages[0].get_contents().get_data()
    assert b" 9.00 Tf" in content
    assert (
        b"q 1.0000 0.0000 0.2000 rg "
        b"BT 0.866025 -0.500000 0.500000 0.866025 10.0000 100.0000 Tm (" in content
    )
    assert content.rstrip().endswith(b" Tj ET Q")


def test_paint_after_turned_text_is_the_same_as_without_it(tmp_path):
    def content(with_turned):
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        surface.add_page()
        style = TextStyle("Helvetica", 9, color=PdfColor(9, 9, 9))
        surface.draw_text(20, 10, "before", style)
        if with_turned:
            surface.draw_turned_text(20, 20, "turned", replace(style, color=PdfColor(1, 2, 3)), 9)
        surface.draw_text(20, 30, "after", style)
        surface.draw_rect(PdfRect(5, 25, 9, 9), fill=PdfColor(1, 1, 1))
        surface.output(tmp_path / "paint.pdf")
        return PdfReader(tmp_path / "paint.pdf").pages[0].get_contents().get_data()

    drawn, plain = content(True), content(False)
    first = drawn.index(b"q 0.0039 0.0078")
    assert drawn[:first] + drawn[drawn.index(b"ET Q\n", first) + 5 :] == plain


@pytest.mark.parametrize("angle", ANGLES)
@pytest.mark.parametrize("pivot", ((0, 0), (30, 6)))
def test_lines_turn_with_their_box(tmp_path, angle, pivot):
    settings = {"fit": "wrap", "align": "right", "box": (80, 60, 15, 24)}
    upright = plan_elements(tmp_path, label(0, **settings), QR)["spine"]
    plan = plan_elements(tmp_path, label(angle, pivot=list(pivot), **settings), QR)["spine"]

    center = (80 + pivot[0], 60 + pivot[1])
    assert len(plan.placed_text) == 2
    for piece, flat in zip(plan.placed_text, upright.placed_text, strict=True):
        assert start(piece) == pytest.approx(turned(start(flat), angle, center))
        assert piece.angle_deg == angle
        assert (piece.text, piece.style, piece.width_mm) == (flat.text, flat.style, flat.width_mm)
    corners = [turned(corner, angle, center) for corner in ((80, 60), (95, 60), (95, 84), (80, 84))]
    xs, ys = zip(*corners, strict=True)
    assert edges(plan.layout.rect) == pytest.approx((min(xs), min(ys), max(xs), max(ys)))


@pytest.mark.parametrize("style", ("body", "numeral", "label"))
@pytest.mark.parametrize("angle", ANGLES)
def test_reported_ink_covers_every_painted_pixel(tmp_path, style, angle):
    settings = {"style": style, "pivot": [30, 10], "align": "center", "text": "Qjy", "fit": "fail"}
    element = label(angle, box=(75, 90, 60, 20), **settings)
    inputs, result = render_elements(tmp_path, element, QR)
    spine, code = result.layout_report.pages[0].components
    assert len(spine.ink_regions) == 3
    assert ink_outside(inputs.output_path, (*spine.ink_regions, code.rect)) is None
    assert ink_outside(inputs.output_path, (*spine.ink_regions[1:], code.rect)) is not None


def test_turned_text_adapts_to_the_paper(tmp_path):
    across, down = LETTER.width_mm / A4.width_mm, LETTER.height_mm / A4.height_mm
    side = label(-90, box=(10, 250, 200, 6), align="right")
    tilted = label(30, box=(80, 60, 60, 12), pivot=[30, 6], align="center") | {"key": "tilted"}
    plans = {size: plan_elements(tmp_path, side, tilted, QR, size=size) for size in (A4, LETTER)}

    # Read upwards, a line takes the height of the page, and its thickness the width.
    left, top, _, bottom = edges(plans[LETTER]["spine"].layout.rect)
    assert (left, top, bottom) == pytest.approx((10 * across, 50 * down, 250 * down))
    (line,) = plans[LETTER]["spine"].placed_text
    assert line.baseline_y_mm - line.width_mm == pytest.approx(50 * down)

    for size, scale in ((A4, (1, 1)), (LETTER, (across, down))):
        (line,) = plans[size]["tilted"].placed_text
        assert line.angle_deg == 30
        assert line.style.size_pt == 10
        # The middle of the line stays straight above the pivot, seen along the text.
        middle = turned(start(line), -30, (110 * scale[0], 66 * scale[1]))
        assert middle[0] + line.width_mm / 2 == pytest.approx(110 * scale[0])


def test_turned_text_fails_wraps_and_shrinks_in_its_own_box(tmp_path):
    long = partial(label, 90, text="Longer than its box is wide", box=(80, 60, 25, 14))
    with pytest.raises(ValueError, match="max_width_mm.*p1-spine"):
        plan_elements(tmp_path, long(), QR)
    wrapped = plan_elements(tmp_path, long(fit="wrap"), QR)["spine"]
    assert [piece.text for piece in wrapped.placed_text] == ["Longer than its", "box is wide"]
    first, second = wrapped.placed_text
    assert first.x_mm > second.x_mm
    assert first.baseline_y_mm == pytest.approx(second.baseline_y_mm) == pytest.approx(60)
    shrunk = plan_elements(tmp_path, long(fit="shrink", max_lines=1, box=(80, 60, 34, 14)), QR)[
        "spine"
    ]
    assert 6 <= shrunk.layout.font_size_pt < 10
    with pytest.raises(ValueError, match="cannot shrink enough.*p1-spine"):
        plan_elements(tmp_path, long(fit="shrink", max_lines=1, box=(80, 60, 12, 14)), QR)


def test_turned_runs_stay_on_one_baseline(tmp_path):
    runs = [{"text": "2", "style": "numeral"}, {"text": " of "}, {"text": "3", "style": "strong"}]
    plan = plan_elements(tmp_path, label(-37, runs=runs, box=(80, 90, 60, 18)), QR)["spine"]
    two, of, three = plan.placed_text
    assert start(of) == pytest.approx(
        turned((two.x_mm + two.width_mm, two.baseline_y_mm), -37, start(two))
    )
    assert start(three) == pytest.approx(
        turned((of.x_mm + of.width_mm, of.baseline_y_mm), -37, start(of))
    )


def test_turned_text_works_in_groups_stretches_and_repeats(tmp_path):
    tent = label(180, box=(5, 5, 20, 8), pivot=[10, 4], stretch_x=True)
    card = {"key": "card", "kind": "group", "ref": "card", "box": [30, 40, 85, 45]}
    dots = label(90, box=(20, 100, 25, 6), repeat=3, step=[25, 2])
    plans = plan_elements(tmp_path, card, dots, QR, components={"card": [tent]})

    # The middle of the box stays its middle when the box is stretched to the edge of the group.
    assert edges(plans["card-0-spine"].layout.rect) == pytest.approx((35, 45, 115, 53))
    (line,) = plans["card-0-spine"].placed_text
    assert line.x_mm == pytest.approx(115)
    assert [plans[f"spine-{n}-spine"].placed_text[0].baseline_y_mm for n in range(3)] == [
        100,
        102,
        104,
    ]
    first, second = (plans[f"spine-{n}-spine"].placed_text[0].x_mm for n in range(2))
    assert second - first == pytest.approx(25)


def test_turned_text_in_a_measured_section_keeps_its_box(tmp_path):
    surface = FpdfSurface(page_width_mm=210, page_height_mm=297)
    template = load_design_style(write_design(tmp_path, [QR])).template
    painter = Artwork(surface, template, PdfRect(0, 0, 210, 297))
    spine = LayoutElement.model_validate_json(json.dumps(label(90, box=(8, 2, 30, 6))))
    (plan,) = place_elements(painter, (spine,), {}, 10, 20, "section", height=60, width=100)
    assert edges(plan.layout.rect) == pytest.approx((12, 22, 18, 52))


def test_turned_text_off_the_page_is_refused(tmp_path):
    with pytest.raises(ValueError, match="component outside page bounds: p1-spine"):
        plan_elements(tmp_path, label(-90, box=(5, 40, 60, 8)), QR)
    with pytest.raises(ValueError, match="component outside page bounds: p1-spine"):
        plan_elements(tmp_path, label(30, box=(190, 40, 30, 8)), QR)


def test_turned_text_over_a_code_or_other_text_is_refused(tmp_path):
    note = {"key": "note", "kind": "text", "box": [82, 64, 40, 8], "text": "note", "style": "body"}
    for others in ((QR, label(30, box=(70, 200, 60, 12))), (label(30), note), (note, label(30))):
        with pytest.raises(ValueError, match=r"beside.*rectangles overlap"):
            plan_elements(tmp_path, *others)
    other = label(-37, box=(80, 66, 60, 12)) | {"key": "other"}
    with pytest.raises(ValueError, match="p1-spine beside p1-other"):
        plan_elements(tmp_path, label(30), other)


def test_free_corner_beside_tilted_text_can_be_used(tmp_path):
    tilted = label(45, text="A long tilted line of text", box=(80, 60, 60, 12))
    note = {"key": "note", "kind": "text", "box": [100, 62, 9, 6], "text": "note", "style": "body"}
    plans = plan_elements(tmp_path, tilted, note, QR)
    assert plans["spine"].layout.used_rect.overlaps(plans["note"].layout.used_rect)


def test_rendered_turned_text_is_real_text_and_is_checked(tmp_path):
    spine = label(-37, box=(30, 120, 90, 12), text="Backup {doc_id}")
    inputs, result = render_elements(tmp_path, spine, QR)
    check = partial(validate_rendered_pdf_document, inputs=inputs, document_label="external")
    check(result=result)
    assert "Backup" in PdfReader(inputs.output_path).pages[0].extract_text()

    page = result.layout_report.pages[0]
    component = page.components[0]
    (line,) = component.text_lines
    for change in (
        {"angle_deg": -36.9},
        {"angle_deg": 37},
        {"angle_deg": 0},
        {"font_size_pt": 10.5},
        {"x_mm": line.x_mm + 0.1},
        {"text": "Backup"},
        {"color": (0, 0, 0)},
    ):
        wrong = replace(component, text_lines=(replace(line, **change),))
        pages = (replace(page, components=(wrong, *page.components[1:])),)
        report = replace(result.layout_report, pages=pages)
        with pytest.raises(RenderValidationError):
            check(result=replace(result, layout_report=report))


def test_layout_debug_output_lists_the_ink_of_turned_text_only(tmp_path):
    note = {"key": "note", "kind": "text", "box": [20, 20, 40, 8], "text": "note", "style": "body"}
    inputs, _ = render_elements(tmp_path, label(), note, QR)
    debug = tmp_path / "layout.json"
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=debug))
    spine, upright, code = json.loads(debug.read_text())["pages"][0]["components"]
    assert len(spine["ink_regions"]) == len("TurnedQuay")
    assert "ink_regions" not in upright.keys() | code.keys()


def test_vertical_extent_is_that_of_the_turned_box():
    def extent(angle):
        element = label(angle, box=(80, 60, 30, 8), pivot=[30, 0])
        return LayoutElement.model_validate_json(json.dumps(element)).vertical_extent

    assert extent(90) == pytest.approx((30, 60))
    assert extent(-90) == pytest.approx((60, 90))
    assert LayoutElement(key="a", kind="panel", box=(0, 3, 5, 9)).vertical_extent == (3, 12)
