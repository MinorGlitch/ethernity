"""Filled and stroked outlines in templates."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.direct_pdf.artwork import Artwork, place_elements
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle
from ethernity.render.errors import RenderValidationError
from ethernity.render.template import LayoutElement
from ethernity.render.validation import validate_rendered_pdf_document
from tests.rendering.external_design import (
    A4,
    INK,
    LETTER,
    QR,
    edges,
    load_elements,
    plan_elements,
    render_elements,
    write_design,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

TRIANGLE = [[0, 0], [20, 0], [10, 10]]
# The curve reaches 6 mm up, its control points 8 mm.
ARCH = [[0, 6], [0, -2, 20, -2, 20, 6]]


def path(outlines, *, box=(20, 30, 20, 10), closed=True, proportional=False, **settings):
    shape = {"outlines": outlines, "closed": closed, "proportional": proportional}
    paint = {} if settings.keys() & {"fill", "stroke"} else {"fill": INK}
    return {"key": "leaf", "kind": "path", "box": list(box), "path": shape, **paint, **settings}


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (path([]), "outlines"),
        (path([[[0, 0]]]), "outline 1 needs a start"),
        (path([TRIANGLE, [[0, 0, 1, 1, 2, 2], [3, 3]]]), "outline 2 must start with a point"),
        (path([[[0, 0], [1, 2, 3], [5, 5]]]), "two numbers for a line and six for a curve"),
        (path([[[0, 0], [5, 5]]]), "closed but has no area"),
        (path([[[0, 0], [5, 0], [9, 0]]]), "closed but has no area"),
        (path([[[3, 3], [3, 3]]], closed=False, stroke=INK), "has no length"),
        (path([[[0, 0], [float("nan"), 5], [5, 5]]]), "outlines"),
        (path([[[0, 0], ["{doc_id}", 5], [5, 5]]]), "outlines"),
        (path([[[0, 0], [10_001, 0], [5, 5]]]), "less than or equal to 10000"),
        (path([[[0, 0], [0, -1e308, 1e308, 0, 5, 5]]]), "greater than or equal to -10000"),
        (path([[[0, 0], *[[1, 1], [2, 0]] * 1001]]), "at most 2000 segments"),
        (path([TRIANGLE], box=(0, 0, 19, 10)), "leaves its box"),
        (path([[[0, 5], [0, -2, 20, -2, 20, 5]]], box=(0, 0, 20, 4)), "leaves its box"),
        (path([ARCH], closed=False), "open path has no fill"),
        (path([ARCH], closed=False, stroke=INK, fill=INK), "open path has no fill"),
        ({**path([TRIANGLE]), "fill": None}, "requires a stroke or a fill"),
        (path([TRIANGLE], fill="green"), "fill"),
        (path([TRIANGLE], line_width=0), "line_width"),
        ({**path([TRIANGLE]), "path": {"outlines": [TRIANGLE], "smooth": True}}, "smooth"),
        ({**path([TRIANGLE]), "path": None}, "path requires outlines"),
        ({**path([TRIANGLE]), "kind": "panel"}, "only a path element has outlines"),
    ),
)
def test_impossible_path_is_rejected_when_the_design_loads(tmp_path, element, message):
    with pytest.raises(ValueError, match=message) as caught:
        load_elements(tmp_path, element)
    assert "element 'leaf'" in str(caught.value)


def test_curve_that_leaves_its_box_through_far_control_points_is_refused(tmp_path):
    curve = [6592.133333333333, 28.3, 6586.1, 37.86666666666667, 2.3, 38.4]
    with pytest.raises(ValueError, match=r"element 'leaf'.*leaves its box"):
        load_elements(tmp_path, path([[[20.4, 9.7], curve, [20, 39]]], box=(60, 100, 40, 40)))


def test_curve_may_have_control_points_outside_the_box(tmp_path):
    load_elements(tmp_path, path([ARCH], box=(20, 30, 20, 6)))


@pytest.mark.parametrize(
    ("settings", "paint"),
    (
        ({"fill": PdfColor(255, 0, 51)}, "1.0000 0.0000 0.2000 rg|f"),
        ({"stroke": PdfColor(0, 51, 0), "line_width_mm": 1}, "0.0000 0.2000 0.0000 RG 2.8346 w|S"),
        (
            {"fill": PdfColor(0, 0, 0), "stroke": PdfColor(0, 0, 0), "line_width_mm": 1},
            "0.0000 0.0000 0.0000 rg\n0.0000 0.0000 0.0000 RG 2.8346 w|B",
        ),
    ),
)
def test_path_writes_lines_curves_and_only_its_own_paint(tmp_path, settings, paint):
    surface = FpdfSurface(page_width_mm=72 * 25.4 / 72, page_height_mm=144 * 25.4 / 72)
    surface.add_page()
    point = 25.4 / 72
    square = ((0, 0), (10 * point, 0), (10 * point, 10 * point))
    curve = ((0, 20 * point), tuple(value * point for value in (1, 21, 2, 22, 3, 23)))
    surface.draw_path((square, curve), **settings)
    surface.output(tmp_path / "path.pdf")

    content = PdfReader(tmp_path / "path.pdf").pages[0].get_contents().get_data().decode()

    before, after = paint.split("|")
    assert content.rstrip().endswith(
        f"q 1 j 0 J\n{before}\n"
        "0.0000 144.0000 m\n10.0000 144.0000 l\n10.0000 134.0000 l\nh\n"
        "0.0000 124.0000 m\n1.0000 123.0000 2.0000 122.0000 3.0000 121.0000 c\nh\n"
        f"{after} Q"
    )
    assert " gs" not in content


def test_open_path_is_not_closed_and_cannot_be_filled(tmp_path):
    surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
    surface.add_page()
    surface.draw_path((((0, 0), (5, 5)),), closed=False, stroke=PdfColor(1, 2, 3))
    with pytest.raises(ValueError, match="open path has no fill"):
        surface.draw_path((((0, 0), (5, 5)),), closed=False, fill=PdfColor(1, 2, 3))
    surface.output(tmp_path / "path.pdf")
    assert b"\nh\n" not in PdfReader(tmp_path / "path.pdf").pages[0].get_contents().get_data()


def test_paint_after_a_path_is_the_same_as_without_it(tmp_path):
    def content(with_path):
        surface = FpdfSurface(page_width_mm=80, page_height_mm=60)
        surface.add_page()
        surface.draw_rect(PdfRect(5, 5, 9, 9), stroke=PdfColor(9, 9, 9), fill=PdfColor(1, 1, 1))
        if with_path:
            surface.draw_path((((0, 0), (5, 5), (5, 0)),), fill=PdfColor(1, 2, 3))
        surface.draw_rect(PdfRect(5, 25, 9, 9), stroke=PdfColor(9, 9, 9), fill=PdfColor(1, 1, 1))
        surface.draw_text(20, 20, "after", TextStyle("Helvetica", 9))
        surface.output(tmp_path / "paint.pdf")
        return PdfReader(tmp_path / "paint.pdf").pages[0].get_contents().get_data()

    drawn, plain = content(True), content(False)
    start, end = drawn.index(b"q 1 j"), drawn.index(b"f Q\n") + 4
    assert drawn[:start] + drawn[end:] == plain


def test_path_reports_its_curve_and_half_its_line(tmp_path):
    settings = {"closed": False, "stroke": INK, "line_width": 0.4}
    plans = plan_elements(tmp_path, path([ARCH], **settings), QR)
    assert edges(plans["leaf"].layout.rect) == pytest.approx((19.8, 29.8, 40.2, 36.2))
    assert plans["leaf"].layout.component_type == "path"


def test_path_adapts_to_the_paper_and_can_keep_its_proportions(tmp_path):
    across, down = LETTER.width_mm / A4.width_mm, LETTER.height_mm / A4.height_mm
    band = path([[[0, 0], [210, 0], [210, 10], [0, 10]]], box=(0, 0, 210, 10))
    leaf = path([TRIANGLE], proportional=True)
    plans = plan_elements(tmp_path, {**band, "key": "band"}, leaf, QR, size=LETTER)

    assert edges(plans["band"].layout.rect) == pytest.approx((0, 0, LETTER.width_mm, 10 * down))
    left, top, right, bottom = edges(plans["leaf"].layout.rect)
    assert (right - left, bottom - top) == pytest.approx((20 * down, 10 * down))
    assert ((left + right) / 2, (top + bottom) / 2) == pytest.approx((30 * across, 35 * down))


def test_path_works_in_groups_stretches_and_repeats(tmp_path):
    divider = path([[[0, 2], [5, 0, 15, 0, 20, 2]]], box=(5, 1, 20, 2), closed=False, stroke=INK)
    components = {
        "card": [
            {**divider, "key": "divider", "stretch_x": True},
            {**path([TRIANGLE], box=(5, 5, 20, 10)), "stretch_x": True, "stretch_y": True},
            {**path([TRIANGLE], box=(5, 5, 20, 10), proportional=True), "key": "kept"}
            | {"stretch_x": True, "stretch_y": True},
        ]
    }
    card = {"key": "card", "kind": "group", "ref": "card", "box": [30, 40, 85, 45]}
    dots = path([TRIANGLE], box=(10, 100, 20, 10), repeat=3, step=[25, 2])
    plans = plan_elements(tmp_path, card, dots, QR, components=components)

    left, _, right, _ = edges(plans["card-0-divider"].layout.rect)
    assert (left, right) == pytest.approx((34.9, 115.1))
    assert edges(plans["card-0-leaf"].layout.rect) == pytest.approx((35, 45, 115, 85))
    assert edges(plans["card-0-kept"].layout.rect) == pytest.approx((35, 45, 115, 85))
    assert [plans[f"leaf-{n}-leaf"].layout.rect.x_mm for n in range(3)] == [10, 35, 60]
    assert [plans[f"leaf-{n}-leaf"].layout.rect.y_mm for n in range(3)] == [100, 102, 104]


def test_path_in_a_measured_section_keeps_its_height_unless_it_stretches(tmp_path):
    surface = FpdfSurface(page_width_mm=210, page_height_mm=297)
    template = load_design_style(write_design(tmp_path, [QR])).template
    painter = Artwork(surface, template, PdfRect(0, 0, 210, 297))
    leaf = LayoutElement.model_validate_json(json.dumps(path([TRIANGLE], box=(0, 0, 20, 10))))
    tall = leaf.model_copy(update={"key": "tall", "stretch_y": True})

    plans = place_elements(painter, (leaf, tall), {}, 10, 10, "section", height=40, width=100)

    assert [edges(plan.layout.rect) for plan in plans] == [(10, 10, 30, 20), (10, 10, 30, 50)]


def test_path_without_room_in_its_group_is_refused_by_name(tmp_path):
    components = {"card": [{**path([TRIANGLE], box=(5, 5, 20, 10)), "stretch_x": True}]}
    card = {"key": "card", "kind": "group", "ref": "card", "box": [30, 40, 4, 0]}
    with pytest.raises(ValueError, match="leaf has no room for its path"):
        plan_elements(tmp_path, card, QR, components=components)


@pytest.mark.parametrize("box", ((-1, 30, 20, 10), (195, 30, 20, 10), (20, 290, 20, 10)))
def test_path_off_the_page_is_refused(tmp_path, box):
    with pytest.raises(ValueError, match="component outside page bounds: p1-leaf"):
        plan_elements(tmp_path, path([TRIANGLE], box=box), QR)


def test_line_width_counts_at_the_edge_of_the_page(tmp_path):
    plan_elements(tmp_path, path([TRIANGLE], box=(0, 0, 20, 10)), QR)
    with pytest.raises(ValueError, match="component outside page bounds: p1-leaf"):
        plan_elements(tmp_path, path([TRIANGLE], box=(0, 0, 20, 10), stroke=INK), QR)


def test_path_over_a_code_is_refused_and_one_under_it_is_printed(tmp_path):
    shape = path([TRIANGLE], box=(130, 270, 20, 15))
    with pytest.raises(ValueError, match="p1-leaf over p1-code.*rectangles overlap"):
        plan_elements(tmp_path, QR, shape)

    inputs, result = render_elements(tmp_path, shape, QR)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")


def test_rendered_path_passes_validation_and_hidden_text_does_not(tmp_path):
    note = {"key": "note", "kind": "text", "box": [22, 30, 60, 8], "text": "note", "style": "body"}
    ornament = path([TRIANGLE, ARCH], box=(20, 50, 20, 10), stroke="#961414")
    inputs, result = render_elements(tmp_path, ornament, note, QR)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")

    cover = path([[[0, 0], [60, 0], [60, 10], [0, 10]]], box=(20, 30, 60, 10))
    inputs, result = render_elements(tmp_path, note, cover, QR)
    with pytest.raises(RenderValidationError, match="covered or unreadable"):
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")


def test_layout_debug_output_lists_the_bounds_of_a_path(tmp_path):
    inputs, _ = render_elements(tmp_path, path([TRIANGLE]), QR)
    debug = tmp_path / "layout.json"
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=debug))
    component = json.loads(debug.read_text())["pages"][0]["components"][0]
    assert component["component_type"] == "path"
    assert component["rect"]["right_mm"] == pytest.approx(40)
