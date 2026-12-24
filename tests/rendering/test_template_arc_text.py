"""Text elements that follow a circle."""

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
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfRect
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

CENTER = (105, 100)
LINES = tuple(
    (direction, side)
    for direction in ("clockwise", "counterclockwise")
    for side in ("outside", "inside")
)


def seal(text="KEEP THIS SHEET", *, box=(65, 60, 80, 80), arc=None, **settings):
    circle = {"center": [box[2] / 2, box[3] / 2], "radius": 30} | (arc or {})
    element = {"key": "seal", "kind": "text", "box": list(box), "style": "label", "text": text}
    return element | {"align": "center", "arc": circle} | settings


def polar(point, center=CENTER):
    """Return the distance from the center and the clockwise bearing in degrees."""
    x, y = point[0] - center[0], point[1] - center[1]
    return math.hypot(x, y), math.degrees(math.atan2(y, x))


def foot(piece):
    """Return the middle of the baseline of a glyph."""
    angle = math.radians(piece.angle_deg)
    return (
        piece.x_mm + piece.width_mm / 2 * math.cos(angle),
        piece.baseline_y_mm + piece.width_mm / 2 * math.sin(angle),
    )


def same_angle(first, second):
    return math.cos(math.radians(first - second)) == pytest.approx(1)


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (seal(arc={"radius": 0}), "radius"),
        (seal(arc={"radius": -4}), "radius"),
        (seal(arc={"radius": float("nan")}), "radius"),
        (seal(arc={"radius": "{shard_total}"}), "radius"),
        (seal(arc={"center": [40]}), "center"),
        (seal(arc={"at": 361}), "at"),
        (seal(arc={"sweep": 0}), "sweep"),
        (seal(arc={"sweep": 361}), "sweep"),
        (seal(arc={"direction": "left"}), "direction"),
        (seal(arc={"side": "top"}), "side"),
        (seal(arc={"start": 5}), "start"),
        ({**seal(), "arc": {"radius": 30}}, "center"),
        ({**seal(), "kind": "ellipse", "fill": "#ffffff"}, "only a text element has an arc"),
        (seal(angle=20), "placed by the arc, not by an angle"),
        (seal("", runs=[{"text": "2 of 3"}]), "one style, not runs"),
        (seal(fit="wrap"), "cannot wrap or have max_lines"),
        (seal(max_lines=1), "cannot wrap or have max_lines"),
        (seal(after="code"), "cannot follow another element"),
        (seal(metadata="recovery_quorum"), "recovery value cannot be printed on an arc"),
        (seal("{payload}"), "recovery value cannot be printed on an arc"),
        ({**seal(), "box": [65, 60, 80, 0]}, "a box with a width and a height"),
        (seal(style="loud"), "unknown text style: loud"),
    ),
)
def test_impossible_arc_is_rejected_when_the_design_loads(tmp_path, element, message):
    with pytest.raises(ValueError, match=message) as caught:
        load_elements(tmp_path, QR, element)
    assert "element 'seal'" in str(caught.value)


@pytest.mark.parametrize(("direction", "side"), LINES)
@pytest.mark.parametrize("at", (-90, 90, 15))
def test_glyphs_stand_on_the_circle_along_its_tangent(tmp_path, direction, side, at):
    arc = {"direction": direction, "side": side, "at": at}
    plan = plan_elements(tmp_path, seal(arc=arc), QR)["seal"]
    turn = 1 if direction == "clockwise" else -1

    assert "".join(piece.text for piece in plan.placed_text) == "KEEP THIS SHEET"
    distances, bearings = zip(*(polar(foot(piece)) for piece in plan.placed_text), strict=True)
    assert max(distances) == pytest.approx(min(distances))
    for piece, bearing in zip(plan.placed_text, bearings, strict=True):
        assert same_angle(piece.angle_deg, bearing + 90 * turn)
    # The letters read on in their direction, and their middle is where the arc says.
    turns = [math.sin(math.radians(b - a)) for a, b in zip(bearings, bearings[1:], strict=False)]
    assert all(value * turn > 0 for value in turns)
    first, last = plan.placed_text[0], plan.placed_text[-1]
    reach = [math.degrees(piece.width_mm / 2 / distances[0]) * turn for piece in (first, last)]
    ends = bearings[0] - reach[0], bearings[-1] + reach[1]
    assert same_angle(sum(ends) / 2, at)


@pytest.mark.parametrize(("direction", "side"), LINES)
def test_letters_fill_the_band_beside_the_circle(tmp_path, direction, side):
    arc = {"direction": direction, "side": side, "radius": 30}
    inputs, _ = render_elements(tmp_path, seal("HHHHHH", arc=arc), QR)
    ring = {"key": "ring", "kind": "ellipse", "fill": "#ffffff", "stroke": "#ffffff"}
    # A white disc hides letters inside the circle, and only those.
    disc = ring | {"box": [74.7, 69.7, 60.6, 60.6], "line_width": 0.01}
    covered, _ = render_elements(tmp_path, seal("HHHHHH", arc=arc), disc, QR)
    code = PdfRect(*QR["box"])
    assert ink_outside(inputs.output_path, (code,)) is not None
    assert (ink_outside(covered.output_path, (code,)) is None) == (side == "inside")


@pytest.mark.parametrize("direction", ("clockwise", "counterclockwise"))
def test_text_starts_or_ends_at_its_place_on_the_arc(tmp_path, direction):
    def pieces(align):
        arc = {"at": 10, "direction": direction}
        return plan_elements(tmp_path, seal(arc=arc, align=align), QR)["seal"].placed_text

    first, last = pieces("left")[0], pieces("right")[-1]
    angle = math.radians(last.angle_deg)
    end = (
        last.x_mm + last.width_mm * math.cos(angle),
        last.baseline_y_mm + last.width_mm * math.sin(angle),
    )
    # The end of a straight letter lies a little beside the circle, not along it.
    assert polar((first.x_mm, first.baseline_y_mm))[1] == pytest.approx(10, abs=0.05)
    assert polar(end)[1] == pytest.approx(10, abs=0.05)


@pytest.mark.parametrize(("direction", "side"), LINES)
@pytest.mark.parametrize("style", ("label", "numeral"))
def test_reported_ink_covers_every_painted_pixel(tmp_path, direction, side, style):
    arc = {"direction": direction, "side": side, "at": 40}
    inputs, result = render_elements(tmp_path, seal("jQy fgT", arc=arc, style=style), QR)
    text, code = result.layout_report.pages[0].components
    assert len(text.ink_regions) == 6
    assert ink_outside(inputs.output_path, (*text.ink_regions, code.rect)) is None
    lefts, tops, rights, bottoms = zip(*map(edges, text.ink_regions), strict=True)
    assert edges(text.used_rect) == pytest.approx(
        (min(lefts), min(tops), max(rights), max(bottoms))
    )


def test_text_longer_than_its_arc_fails_or_shrinks(tmp_path):
    with pytest.raises(ValueError, match="longer than its arc.*p1-seal"):
        plan_elements(tmp_path, seal(arc={"sweep": 50}), QR)
    shrunk = plan_elements(tmp_path, seal(arc={"sweep": 50}, fit="shrink"), QR)["seal"]
    assert 6 <= shrunk.layout.font_size_pt < 8
    bearings = [polar(foot(piece))[1] for piece in shrunk.placed_text]
    assert bearings[-1] - bearings[0] < 50
    with pytest.raises(ValueError, match="cannot shrink enough.*p1-seal"):
        plan_elements(tmp_path, seal(arc={"sweep": 30}, fit="shrink"), QR)


def test_text_that_leaves_its_box_fails_or_shrinks(tmp_path):
    tight = partial(seal, "HHH", box=(65, 60, 68, 68), style="numeral")
    with pytest.raises(ValueError, match="leaves its box.*p1-seal"):
        plan_elements(tmp_path, tight(), QR)
    shrunk = plan_elements(tmp_path, tight(fit="shrink"), QR)["seal"]
    assert 6 <= shrunk.layout.font_size_pt < 34


def test_line_break_and_tiny_circle_are_refused(tmp_path):
    with pytest.raises(ValueError, match="has a line break.*p1-seal"):
        plan_elements(tmp_path, seal("two\nlines"), QR)
    for side, radius in (("outside", 3), ("inside", 5)):
        with pytest.raises(ValueError, match="too small for its text size.*p1-seal"):
            plan_elements(tmp_path, seal("AB", arc={"radius": radius, "side": side}), QR)


def test_arc_stays_a_circle_on_every_paper_size(tmp_path):
    plans = {size: plan_elements(tmp_path, seal(), QR, size=size)["seal"] for size in (A4, LETTER)}
    across, down = LETTER.width_mm / A4.width_mm, LETTER.height_mm / A4.height_mm
    center = CENTER[0] * across, CENTER[1] * down
    distances = [polar(foot(piece), center)[0] for piece in plans[LETTER].placed_text]
    assert distances == pytest.approx([30 * down] * len(distances))
    assert plans[LETTER].layout.font_size_pt == plans[A4].layout.font_size_pt == 8


def test_arc_works_in_groups_stretches_and_repeats(tmp_path):
    child = seal(box=(5, 5, 40, 40), arc={"radius": 14}) | {"stretch_x": True, "stretch_y": True}
    card = {"key": "card", "kind": "group", "ref": "card", "box": [20, 20, 85, 75]}
    small = seal("ABC", box=(20, 120, 40, 40), arc={"radius": 14}, repeat=3, step=[45, 5])
    plans = plan_elements(tmp_path, card, small, QR, components={"card": [child]})

    # The box grows from 40 by 40 to 80 by 70, so the circle grows to 70/40 of its size.
    stretched = plans["card-0-seal"]
    assert edges(stretched.layout.rect) == pytest.approx((25, 25, 105, 95))
    for piece in stretched.placed_text:
        assert polar(foot(piece), (65, 60))[0] == pytest.approx(24.5)
    for index in range(3):
        for piece in plans[f"seal-{index}-seal"].placed_text:
            center = (40 + 45 * index, 140 + 5 * index)
            assert polar(foot(piece), center)[0] == pytest.approx(14)


def test_arc_in_a_measured_section_keeps_its_size(tmp_path):
    surface = FpdfSurface(page_width_mm=210, page_height_mm=297)
    template = load_design_style(write_design(tmp_path, [QR])).template
    painter = Artwork(surface, template, PdfRect(0, 0, 210, 297))
    data = seal("ABC", box=(0, 0, 40, 40), arc={"radius": 14}, style="body")
    element = LayoutElement.model_validate_json(json.dumps(data))
    (plan,) = place_elements(painter, (element,), {}, 10, 10, "section", height=90, width=100)
    assert edges(plan.layout.rect) == (10, 10, 50, 50)


def test_arc_off_the_page_or_over_a_code_or_text_is_refused(tmp_path):
    with pytest.raises(ValueError, match="component outside page bounds: p1-seal"):
        plan_elements(tmp_path, seal(box=(-10, 60, 80, 80)), QR)
    with pytest.raises(ValueError, match=r"beside.*rectangles overlap"):
        plan_elements(tmp_path, seal(box=(60, 200, 80, 80)), QR)
    note = {"key": "note", "kind": "text", "box": [90, 66, 30, 8], "text": "a note in the way"}
    with pytest.raises(ValueError, match=r"p1-seal beside p1-note.*rectangles overlap"):
        plan_elements(tmp_path, seal(), note | {"style": "body"}, QR)


def test_code_and_text_may_stand_inside_a_ring_of_text(tmp_path):
    ring = seal(
        "KEEP THIS SHEET SAFE " * 3,
        box=(50, 190, 100, 100),
        arc={"radius": 45},
    )
    code = QR | {"box": [75, 215, 50, 50]}
    inputs, result = render_elements(tmp_path, ring, code)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")
    names = [check.constraint_id for check in result.layout_report.pages[0].separation_constraints]
    assert "p1-seal beside p1-code" in names


def test_empty_value_on_an_arc_prints_nothing(tmp_path):
    for text in ("", "  "):
        plan = plan_elements(tmp_path, seal(text), QR)["seal"]
        assert plan.layout.ink_regions == ()
        assert plan.layout.used_rect.width_mm == 0


def test_rendered_arc_is_real_text_and_is_checked(tmp_path):
    words = seal("KEEP {short_id_label}", arc={"direction": "counterclockwise", "at": 90})
    inputs, result = render_elements(tmp_path, words, QR)
    check = partial(validate_rendered_pdf_document, inputs=inputs, document_label="external")
    check(result=result)
    printed = "".join(PdfReader(inputs.output_path).pages[0].extract_text().split())
    assert "KEEP" in printed

    page = result.layout_report.pages[0]
    component = page.components[0]
    first, *others = component.text_lines
    for lines in (
        others,
        (replace(first, angle_deg=first.angle_deg + 0.01), *others),
        (replace(first, baseline_y_mm=first.baseline_y_mm + 0.1), *others),
        (others[0], first, *others[1:]),
    ):
        wrong = replace(component, text_lines=tuple(lines))
        pages = (replace(page, components=(wrong, *page.components[1:])),)
        report = replace(result.layout_report, pages=pages)
        with pytest.raises(RenderValidationError):
            check(result=replace(result, layout_report=report))


def test_layout_debug_output_lists_the_glyphs_of_an_arc(tmp_path):
    inputs, _ = render_elements(tmp_path, seal(), QR)
    debug = tmp_path / "layout.json"
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=debug))
    component = json.loads(debug.read_text())["pages"][0]["components"][0]
    assert len(component["ink_regions"]) == len("KEEPTHISSHEET")
    assert component["line_count"] == 1
