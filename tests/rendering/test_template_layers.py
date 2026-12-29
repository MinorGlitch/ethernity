"""Layers, page scale, QR codes, hatching and columns of rows in a stack."""

from __future__ import annotations

import pytest

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf import engine, flow
from ethernity.render.direct_pdf.components import LinePlan
from tests.support.documents import QR, edges, inputs_for, plan_elements
from tests.support.samples import A4, A5, LETTER

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

PANEL = {"key": "panel", "kind": "panel", "stroke": "#000000"}
SCALE_X, SCALE_Y = LETTER.width_mm / A4.width_mm, LETTER.height_mm / A4.height_mm


def words(key, text="Short", **settings):
    return {"key": key, "kind": "text", "text": text, "style": "body", "fit": "wrap", **settings}


def stack(*children, key="card", box=(20, 30, 80, 40), stroke=None, **layout):
    element = {"key": key, "kind": "stack", "box": list(box), "stroke": stroke}
    return element | {"stack": {**layout, "children": children}}


def rects(plans, *keys):
    return [edges(plans[key].layout.rect) for key in keys]


def row(key, height=10.0, after=0.0):
    sizing = flow.Sizing(height=height, margin=(0, 0, after, 0))
    return flow.Leaf(key, sizing, lambda width: flow.Size(0, 0), lambda rect: None)


def test_layers_fill_their_stack_unless_they_have_a_size_or_a_box(tmp_path):
    inset = {"key": "inset", "kind": "rule", "fill": "#000000", "margin": [1, 2, 3, 4]}
    sized = {"key": "sized", "kind": "rule", "fill": "#000000", "width": 10, "height": 5}
    boxed = words("boxed", box=[5, 6, 30, 5])
    element = stack(PANEL, inset, sized, boxed, direction="layers", align="end", justify="end")

    plans = plan_elements(tmp_path, element, QR)

    assert rects(plans, "panel", "inset", "sized", "boxed") == pytest.approx(
        [(20, 30, 100, 70), (24, 31, 98, 67), (90, 65, 100, 70), (25, 36, 55, 41)]
    )


def test_layer_is_no_larger_than_its_stack_but_reaches_out_by_a_negative_offset(tmp_path):
    tall = {"key": "tall", "kind": "rule", "fill": "#000000", "box": [0, 2, 10, 60]}
    frame = {"key": "frame", "kind": "panel", "stroke": "#000000", "box": [-2, -3, 84, 46]}

    plans = plan_elements(tmp_path, stack(tall, frame, direction="layers"), QR)

    assert rects(plans, "tall", "frame") == pytest.approx([(20, 32, 30, 72), (18, 27, 100, 70)])


def test_layers_are_as_large_as_the_largest_of_them_when_the_stack_has_no_height(tmp_path):
    element = stack(
        PANEL, words("label", box=[3, 2, 40, 5]), direction="layers", box=(20, 30, 80, 0)
    )

    plans = plan_elements(tmp_path, element, QR)

    assert rects(plans, "panel") == pytest.approx([(20, 30, 100, 37)])


def test_lengths_in_a_stack_follow_the_page_when_it_says_so(tmp_path):
    bar = {"key": "bar", "kind": "rule", "fill": "#000000", "height": 10, "margin": [0, 0, 0, 5]}
    inner = stack(bar, words("below", height=6), key="inner", gap=2, padding=[1, 3, 4, 3])
    del inner["box"]
    element = stack(inner, scale="page", box=(20, 30, 80, 0))

    plans = plan_elements(tmp_path, element, QR, size=LETTER)

    left, top = 20 * SCALE_X, 30 * SCALE_Y
    assert SCALE_X != pytest.approx(SCALE_Y)
    assert rects(plans, "bar", "below") == pytest.approx(
        [
            (left + 8 * SCALE_X, top + SCALE_Y, left + 77 * SCALE_X, top + 11 * SCALE_Y),
            (left + 3 * SCALE_X, top + 13 * SCALE_Y, left + 77 * SCALE_X, top + 19 * SCALE_Y),
        ]
    )


def test_least_height_of_a_stack_follows_the_page_when_its_lengths_do(tmp_path):
    fixed = stack(words("first"), key="fixed", stroke="#000000") | {"min_height": 20}
    scaled = stack(words("second"), key="scaled", stroke="#000000", scale="page")
    scaled["min_height"] = 20
    del fixed["box"], scaled["box"]

    plans = plan_elements(tmp_path, stack(fixed, scaled, box=(20, 30, 80, 0)), QR, size=LETTER)

    heights = [plans[key].layout.rect.height_mm for key in ("fixed", "scaled")]
    assert heights == pytest.approx([20, 20 * SCALE_Y])


def test_layer_with_a_box_repeats_a_step_further_each_time(tmp_path):
    mark = {"key": "mark", "kind": "rule", "fill": "#000000", "box": [1, 2, 5, 1]}
    marks = {"marks": [mark | {"repeat": 2, "step": [0, 3]}]}
    group = {"key": "marks", "kind": "group", "ref": "marks"}
    element = stack(mark | {"repeat": 3, "step": [10, 0]}, group, direction="layers")

    plans = plan_elements(tmp_path, element, QR, components=marks)

    assert rects(plans, "mark-0-mark", "mark-2-mark", "marks-0-mark-1-mark") == pytest.approx(
        [(21, 32, 26, 33), (41, 32, 46, 33), (21, 35, 26, 36)]
    )


@pytest.mark.parametrize(
    ("change", "problem"),
    (
        ({"after": "panel"}, "takes no after"),
        ({"box": [0, 0, 0, 0], "height": 1, "repeat": 2}, "only a child with a box repeats"),
    ),
)
def test_child_of_a_stack_follows_no_other_and_repeats_only_in_a_box(tmp_path, change, problem):
    mark = {"key": "mark", "kind": "rule", "fill": "#000000", "box": [1, 2, 5, 1]} | change

    with pytest.raises(ValueError, match=problem):
        plan_elements(tmp_path, stack(PANEL, mark, direction="layers"), QR)


def test_component_without_boxes_fills_its_stack_and_is_refused_on_a_page(tmp_path):
    fills = {"fills": [PANEL]}
    group = {"key": "fills", "kind": "group", "ref": "fills"}

    plans = plan_elements(tmp_path, stack(group, direction="layers"), QR, components=fills)

    assert rects(plans, "fills-0-panel") == pytest.approx([(20, 30, 100, 70)])
    with pytest.raises(ValueError, match="component 'fills': element 'panel': .* needs a box"):
        plan_elements(tmp_path, group | {"box": [20, 30, 0, 0]}, QR, components=fills)


def test_component_in_a_stack_takes_no_after(tmp_path):
    mark = {"key": "mark", "kind": "rule", "fill": "#000000", "box": [0, 0, 5, 1]}
    marks = {"marks": [mark, mark | {"key": "next", "after": "mark"}]}
    element = stack({"key": "marks", "kind": "group", "ref": "marks"}, direction="layers")

    with pytest.raises(ValueError, match="component 'marks': child 'next': .* takes no after"):
        plan_elements(tmp_path, element, QR, components=marks)


@pytest.mark.parametrize(("align", "left"), (("left", 25), ("center", 47.5), ("right", 70)))
def test_qr_code_in_a_stack_is_the_largest_square_that_its_room_holds(tmp_path, align, left):
    code = {"key": "code", "kind": "image", "qr_slot": 0, "height": "fill", "align": align}
    code["margin"] = [0, 3, 0, 5]
    element = stack(words("above", height=6), code, words("below", height=5), gap=1)

    plans = plan_elements(tmp_path, element)

    assert rects(plans, "code") == pytest.approx([(left, 37, left + 27, 64)])


def test_component_in_a_stack_shows_the_qr_code_of_its_slot(tmp_path):
    card = [
        {"key": "frame", "kind": "panel", "box": [0, 0, 34, 34], "stroke": "#000000"},
        {"key": "label", "kind": "text", "box": [2, 0, 30, 4], "text": "{segment_number}"},
        {"key": "image", "kind": "image", "box": [2, 4, 30, 30]},
    ]
    card[1] |= {"style": "label"}
    group = {"key": "code", "kind": "group", "ref": "card", "qr_slot": 0, "height": "content"}
    area = stack(group, key="area", direction="layers", justify="center", box=(0, 0, 0, 0))
    del area["box"]
    element = stack(words("above", height=6), area | {"height": "fill"})

    plans = plan_elements(tmp_path, element, components={"card": card})

    assert rects(plans, "code-0-frame", "code-0-image") == pytest.approx(
        [(20, 36, 54, 70), (22, 40, 52, 70)]
    )
    assert plans["code-0-label"].lines[0].text == "1"


def test_hatch_draws_slanted_lines_inside_its_margin(tmp_path):
    hatch = {"key": "hatch", "kind": "hatch", "fill": "#808080", "line_width": 0.1}
    hatch |= {"spacing": 5, "margin": [1, 1, 1, 1]}

    plans = plan_elements(tmp_path, stack(PANEL, hatch, direction="layers"), QR)

    lines = [plan for key, plan in plans.items() if key.startswith("hatch-")]
    assert len(lines) == 23
    assert all(isinstance(line, LinePlan) for line in lines)
    for line in lines:
        assert 21 <= line.start_x_mm <= line.end_x_mm <= 99
        assert 31 <= line.start_y_mm <= line.end_y_mm <= 69
        assert line.end_x_mm - line.start_x_mm == pytest.approx(line.end_y_mm - line.start_y_mm)
    assert lines[2].start_x_mm - lines[1].start_x_mm == pytest.approx(0)
    assert lines[1].start_y_mm - lines[2].start_y_mm == pytest.approx(5)


def test_stack_anchored_at_its_bottom_ends_where_its_box_ends(tmp_path):
    def laid_out(*children):
        element = stack(*children, anchor="bottom", stroke="#000000", box=(20, 30, 80, 40))
        return plan_elements(tmp_path, element, QR)

    plans = laid_out(words("value", height=12))

    assert rects(plans, "card", "value") == pytest.approx([(20, 58, 100, 70)] * 2)
    with pytest.raises(ValueError, match="p1-card: its content is 41.00 mm high and its box 40"):
        laid_out(words("value", height=41))


def test_room_of_a_nested_stack_is_what_its_siblings_leave():
    rows = flow.Stack("rows", flow.Sizing(), (), padding=(1, 2, 1, 2))
    card = flow.Stack("card", flow.Sizing(margin=(0, 5, 0, 5)), (row("panel", None), rows))
    card = flow.Stack(card.key, card.sizing, card.children, "layers")
    code = flow.Stack("code", flow.Sizing(height="fill", min_height_mm=30), ())
    page = flow.Stack("page", flow.Sizing(), (code, row("note", 8), card), gap_mm=2)

    assert page.room("rows", flow.Size(100, 120)) == flow.Size(90, 78)
    assert page.room("card", flow.Size(100, 120)) == flow.Size(90, 78)
    assert page.room("absent", flow.Size(100, 120)) is None


def test_rows_fill_columns_in_order_or_in_balance():
    rows = [row(f"row-{number}", after=1) for number in range(7)]

    filled = flow.in_columns(rows, 2, flow.Size(40, 55), balanced=False)
    balanced = flow.in_columns(rows, 2, flow.Size(40, 55), balanced=True)

    assert [[node.key for node in column] for column in filled] == [
        [f"row-{number}" for number in range(5)],
        ["row-5", "row-6"],
    ]
    assert [len(column) for column in balanced] == [4, 3]
    assert flow.in_columns(rows, 2, flow.Size(40, 43), balanced=False) == []
    assert flow.in_columns(rows, 1, flow.Size(40, 77), balanced=True) == [rows]


@pytest.mark.parametrize("design", ("archive", "ledger", "maritime"))
def test_sheet_lines_are_as_long_as_their_text_has_room_for(tmp_path, monkeypatch, design):
    # The room of a line follows the page like the text that prints it, also on a page
    # that is much larger than the drawing.
    drawn_for_a5 = load_page_template(design, A5)
    monkeypatch.setattr(engine, "load_page_template", lambda *_: drawn_for_a5)
    inputs = inputs_for(tmp_path, design, "shard", size=A4, payload_size=900)

    result = render_frames_to_pdf(inputs)

    assert result.document_summary.page_count == 1
    assert result.fallback_summary.fully_consumed
    assert not result.layout_report.overflow
