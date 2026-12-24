"""Stacks: elements placed one after another, each after the one before is measured."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

from ethernity.config.paths import DESIGNS_RESOURCE_ROOT
from ethernity.render.design_style import load_design_style
from ethernity.render.direct_pdf import flow
from ethernity.render.direct_pdf.artwork import Artwork
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.template import LayoutElement, Template
from tests.rendering.external_design import (
    A4,
    LETTER,
    QR,
    STYLES,
    edges,
    load_elements,
    plan_elements,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

LONG = "A value that needs more than one line in a column this narrow, and then one more."
LAYOUT = ("direction", "gap", "padding", "align", "justify", "anchor", "breaks")


def words(key, text="Short", **settings):
    return {"key": key, "kind": "text", "text": text, "style": "body", "fit": "wrap", **settings}


def stack(*children, key="facts", box=(20, 30, 80, 0), **settings):
    """Return a stack; the settings of the layout go where the template keeps them."""
    layout = {name: settings.pop(name) for name in LAYOUT if name in settings}
    return {
        "key": key,
        "kind": "stack",
        "box": list(box),
        "stack": {**layout, "children": list(children)},
        **settings,
    }


def child(element):
    """Return a stack as a child of another: it has no box of its own."""
    return {name: value for name, value in element.items() if name != "box"}


def rects(plans, *keys):
    return [plans[key].layout.rect for key in keys]


@pytest.mark.parametrize(
    ("element", "message", "named"),
    (
        ({"key": "facts", "kind": "stack", "box": [20, 30, 80, 0]}, "requires children", "facts"),
        (stack(key="facts"), "children", "facts"),
        (
            {**words("note", box=[20, 30, 80, 9]), "stack": stack(words("a"))["stack"]},
            "only",
            "note",
        ),
        (
            stack(words("title", box=[0, 0, 40, 5])),
            "child 'title'.*only a child in layers",
            "facts",
        ),
        (stack(words("title", after="other")), "child 'title'.*no after", "facts"),
        (stack(words("title", angle=90)), "turned text requires a box", "title"),
        (stack({"key": "mark", "kind": "line", "line": [0, 0, 4, 0]}), "holds no line", "facts"),
        (stack(words("title", qr_slot=0)), "only a group or an image shows a QR", "facts"),
        (stack({"key": "bar", "kind": "rule", "fill": "#000000"}), "needs a length", "facts"),
        (
            stack({"key": "bar", "kind": "rule", "height": "content"}),
            "no content to measure",
            "facts",
        ),
        (stack(words("title", style="loud")), "unknown text style: loud", "title"),
        (stack(words("title", width="wide")), "width", "title"),
        (stack(words("title", margin=[1, 2])), "margin", "title"),
        (stack(words("title"), gap=-1), "gap", "facts"),
        (stack(words("title"), direction="up"), "direction", "facts"),
        (stack(child(stack(words("title"), key="inner", anchor="bottom"))), "anchored", "facts"),
        (
            stack(
                words("title"), breaks={"continuation_box": [20, 30, 80, 200]}, box=(20, 30, 80, 9)
            ),
            "cannot have breaks",
            "facts",
        ),
        (words("note", box=[20, 30, 80, 9], width=40), "only a child of a stack has width", "note"),
        (words("note", box=[20, 30, 80, 9], margin=[1, 0, 0, 0]), "has margin", "note"),
        (words("note"), "outside a stack needs a box", "note"),
    ),
)
def test_impossible_stack_is_refused_when_the_design_loads(tmp_path, element, message, named):
    with pytest.raises(ValueError, match=message) as caught:
        load_elements(tmp_path, element, QR)
    assert f"element '{named}'" in str(caught.value)


def test_child_that_grows_pushes_its_sibling_and_the_panel_around_them(tmp_path):
    def laid_out(text):
        element = stack(
            words("value", text),
            words("below"),
            gap=2,
            padding=[1, 3, 4, 3],
            stroke="#000000",
        )
        return rects(plan_elements(tmp_path, element, QR), "value", "below", "facts")

    value, below, panel = laid_out("Short")
    long_value, pushed, grown = laid_out(LONG)

    growth = long_value.height_mm - value.height_mm
    assert growth > 4
    assert (value.x_mm, value.y_mm, value.width_mm) == pytest.approx((23, 31, 74))
    assert below.y_mm == pytest.approx(value.bottom_mm + 2)
    assert panel.bottom_mm == pytest.approx(below.bottom_mm + 4)
    assert pushed.y_mm == pytest.approx(below.y_mm + growth)
    assert grown.height_mm == pytest.approx(panel.height_mm + growth)
    assert (pushed.x_mm, grown.y_mm) == (below.x_mm, panel.y_mm)


def test_lengths_in_a_stack_do_not_scale_with_the_page(tmp_path):
    element = stack(words("value"), words("below"), gap=2, padding=[1, 3, 4, 3], min_height=30)

    plans = plan_elements(tmp_path, element, QR, size=LETTER)

    value, below = rects(plans, "value", "below")
    scale_x, scale_y = LETTER.width_mm / A4.width_mm, LETTER.height_mm / A4.height_mm
    assert scale_x != pytest.approx(scale_y)
    assert (value.x_mm, value.y_mm) == pytest.approx((20 * scale_x + 3, 30 * scale_y + 1))
    assert value.width_mm == pytest.approx(80 * scale_x - 6)
    assert below.y_mm == pytest.approx(value.bottom_mm + 2)


def test_child_that_is_not_shown_takes_no_room_and_no_gap(tmp_path):
    element = stack(words("first"), words("absent", visible="shard_index"), words("last"), gap=2)

    plans = plan_elements(tmp_path, element, QR)

    first, last = rects(plans, "first", "last")
    assert "absent" not in plans
    assert last.y_mm == pytest.approx(first.bottom_mm + 2)


def test_stack_with_nothing_to_show_prints_nothing_and_holds_nothing_back(tmp_path):
    empty = stack(words("absent", visible="shard_index"), stroke="#000000", min_height=20)
    after = words("after", box=[20, 10, 80, 9], after="facts", gap_after=3)

    plans = plan_elements(tmp_path, empty, after, QR)

    assert "facts" not in plans
    assert plans["after"].layout.rect.y_mm == pytest.approx(33)


def test_element_after_a_stack_follows_its_measured_bottom(tmp_path):
    after = words("after", box=[20, 10, 80, 9], after="facts", gap_after=3)

    plans = plan_elements(tmp_path, stack(words("value", LONG), stroke="#000000"), after, QR)

    assert plans["after"].layout.rect.y_mm == pytest.approx(
        plans["facts"].layout.rect.bottom_mm + 3
    )


def test_element_after_one_that_is_not_shown_keeps_its_own_place(tmp_path):
    hidden = words("hidden", box=[20, 30, 80, 60], visible="shard_index")
    after = words("after", box=[20, 40, 80, 9], after="hidden", gap_after=3)

    plans = plan_elements(tmp_path, hidden, after, QR)

    assert plans["after"].layout.rect.y_mm == pytest.approx(40)


def test_stack_across_gives_what_is_left_to_the_children_that_fill(tmp_path):
    label = words("label", width=20, height=5, margin=[0, 5, 0, 0])
    element = stack(
        label,
        words("narrow", LONG, width="fill"),
        words("wide", LONG, width="fill", share=2),
        direction="across",
        gap=1,
        padding=[0, 2, 0, 2],
    )

    label_rect, narrow, wide = rects(
        plan_elements(tmp_path, element, QR), "label", "narrow", "wide"
    )

    left = 80 - 4 - 25 - 2
    assert (label_rect.x_mm, label_rect.width_mm, label_rect.height_mm) == pytest.approx(
        (22, 20, 5)
    )
    assert (narrow.x_mm, narrow.width_mm) == pytest.approx((22 + 25 + 1, left / 3))
    assert (wide.x_mm, wide.width_mm) == pytest.approx((narrow.right_mm + 1, 2 * left / 3))
    # Children without a height of their own are as high as the row.
    assert narrow.height_mm == wide.height_mm > 20
    assert {narrow.y_mm, wide.y_mm, label_rect.y_mm} == {30}


def test_text_sized_by_its_content_is_aligned_across_its_stack(tmp_path):
    element = stack(words("mark", "Mark", width="content"), words("line", LONG), align="end")

    mark, line = rects(plan_elements(tmp_path, element, QR), "mark", "line")

    assert mark.width_mm < 12
    assert mark.right_mm == pytest.approx(line.right_mm) == pytest.approx(100)


def test_child_that_fills_takes_the_height_that_is_left(tmp_path):
    bar = {"key": "bar", "kind": "rule", "fill": "#000000", "height": "fill"}
    element = stack(words("top"), bar, words("bottom"), box=(20, 30, 80, 50))

    top, middle, bottom = rects(plan_elements(tmp_path, element, QR), "top", "bar", "bottom")

    assert middle.y_mm == pytest.approx(top.bottom_mm)
    assert bottom.bottom_mm == pytest.approx(80)
    assert middle.height_mm == pytest.approx(50 - top.height_mm - bottom.height_mm)


def test_stack_anchored_at_its_bottom_grows_up_the_page(tmp_path):
    def laid_out(text):
        element = stack(
            words("value", text), anchor="bottom", stroke="#000000", box=(20, 120, 80, 0)
        )
        return rects(plan_elements(tmp_path, element, QR), "facts", "value")

    (panel, value), (grown, long_value) = laid_out("Short"), laid_out(LONG)

    assert panel.bottom_mm == pytest.approx(grown.bottom_mm) == pytest.approx(120)
    assert grown.y_mm == pytest.approx(120 - long_value.height_mm)
    assert grown.y_mm < panel.y_mm == pytest.approx(value.y_mm)


def test_runs_in_a_stack_are_measured_like_text(tmp_path):
    runs = [{"text": "2", "style": "numeral"}, {"text": " of the sheets that were made"}]
    numeral = {"key": "quorum", "kind": "text", "style": "body", "fit": "wrap", "runs": runs}

    quorum, below = rects(
        plan_elements(tmp_path, stack(numeral, words("below"), box=(20, 30, 40, 0)), QR),
        "quorum",
        "below",
    )

    assert quorum.height_mm > 12
    assert below.y_mm == pytest.approx(quorum.bottom_mm)


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (stack(words("value", LONG), box=(20, 30, 80, 5)), "p1-facts: its content is .* mm high"),
        (stack(words("value", width=90)), "p1-value is wider than the room in p1-facts"),
        (
            stack(words("label", width=80), words("value", width="fill"), direction="across"),
            "p1-value has no room left in p1-facts",
        ),
        (stack(words("value", "word " * 400), box=(20, 30, 8, 0)), "outside page bounds"),
        (stack(words("value", "{missing}")), "p1-value: this document has no {missing}"),
    ),
)
def test_stack_that_cannot_fit_is_an_error_that_names_the_element(tmp_path, element, message):
    with pytest.raises(ValueError, match=message):
        plan_elements(tmp_path, element, QR)


def test_repeated_and_grouped_stacks_name_their_children_apart(tmp_path):
    components = {"fact": [stack(words("value"), key="lines", box=(0, 0, 40, 0))]}
    repeated = stack(words("value"), key="again", repeat=2, step=[0, 20], box=(20, 30, 40, 0))
    group = {"key": "card", "kind": "group", "ref": "fact", "box": [80, 30, 0, 0]}

    plans = plan_elements(tmp_path, repeated, group, QR, components=components)

    first, second, grouped = rects(plans, "again-0-value", "again-1-value", "card-0-value")
    assert second.y_mm == pytest.approx(first.y_mm + 20)
    assert (grouped.x_mm, grouped.y_mm) == pytest.approx((80, 30))


@pytest.fixture
def painter():
    template = Template.model_validate_json(
        json.dumps({"styles": STYLES, "documents": {"main": {"first": {"elements": []}}}})
    )
    return Artwork(
        FpdfSurface(page_width_mm=210, page_height_mm=297), template, PdfRect(0, 0, 210, 297)
    )


def rows(count, *, height=10, later=65, **settings):
    """Return a breaking stack of a header and numbered rows of one height."""
    made = [words(f"row-{number}", f"Row {number}", height=height) for number in range(count)]
    return LayoutElement.model_validate_json(
        json.dumps(
            stack(
                words("header", "Header", height=10),
                *made,
                box=(20, 30, 80, 45),
                breaks={"continuation_box": [20, 20, 80, later], "header": 1, **settings},
            )
        )
    )


def page_ids(pages):
    return [[plan.component_id for plan in page] for page in pages]


def test_rows_break_across_pages_and_each_page_starts_with_the_header(painter):
    pages = painter.stack_pages(rows(10), {}, lambda page: f"p{page + 1}")

    assert page_ids(pages) == [
        ["p1-header", "p1-row-0", "p1-row-1", "p1-row-2"],
        ["p2-header", *(f"p2-row-{number}" for number in range(3, 8))],
        ["p3-header", "p3-row-8", "p3-row-9"],
    ]
    assert [edges(plan.layout.rect)[1] for plan in pages[0]] == [30, 40, 50, 60]
    assert [edges(plan.layout.rect)[1] for plan in pages[1]][:2] == [20, 30]


def test_last_page_gets_the_rows_it_must_have_from_the_page_before(painter):
    pages = painter.stack_pages(rows(9, min_rows=2), {}, lambda page: f"p{page + 1}")

    assert [len(page) - 1 for page in pages] == [3, 4, 2]


def test_row_that_keeps_with_the_next_one_does_not_end_a_page(painter):
    element = rows(6)
    assert element.stack is not None
    children = list(element.stack.children)
    children[3] = children[3].model_copy(update={"keep_with_next": True})
    element = element.model_copy(
        update={"stack": element.stack.model_copy(update={"children": tuple(children)})}
    )

    pages = painter.stack_pages(element, {}, lambda page: f"p{page + 1}")

    assert page_ids(pages) == [
        ["p1-header", "p1-row-0", "p1-row-1"],
        ["p2-header", "p2-row-2", "p2-row-3", "p2-row-4", "p2-row-5"],
    ]


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (rows(4, height=40), "p1-facts: page 1 has no room for p1-row-0"),
        (rows(4, height=30, later=35), "p1-facts: page 2 has no room for p2-row-1"),
        (rows(4, height=30, min_rows=2), "page 1 has room for 1 of the 2 rows it must have"),
        (rows(3, height=15, min_rows=2), "pages 1 and 2 cannot both have 2 rows"),
    ),
)
def test_rows_that_no_page_can_hold_are_an_error(painter, element, message):
    with pytest.raises(ValueError, match=message):
        painter.stack_pages(element, {}, lambda page: f"p{page + 1}")


@dataclass
class _Letters:
    """Rows cut from one text, as many letters to a row as the width of its page holds."""

    text: str
    position: int = 0
    taken: int = 0

    def peek(self, page, width_mm):
        self.taken = int(width_mm)
        letters = self.text[self.position : self.position + self.taken]
        if not letters:
            return None
        sizing = flow.Sizing(height=10)
        return flow.Leaf(letters, sizing, lambda width: flow.Size(0, 0), lambda rect: None)

    def advance(self):
        self.position += self.taken

    def mark(self):
        return self.position

    def rewind(self, mark):
        self.position = mark


def test_rows_are_made_again_for_the_width_of_the_page_they_move_to():
    def room(page):
        return flow.Size(3, 30) if page == 0 else flow.Size(5, 30)

    pages = flow.break_rows(_Letters("abcdefghijklmn"), room, flow.BreakRules("text", min_rows=2))

    assert [[row.key for row in page] for page in pages] == [["abc", "def"], ["ghijk", "lmn"]]


def test_metadata_of_the_fixed_field_layouts_is_refused_with_what_replaced_it(tmp_path):
    style = json.loads((DESIGNS_RESOURCE_ROOT / "ledger" / "style.json").read_text())
    style["template"]["documents"]["recovery"]["recovery"]["metadata"] = {
        "box": [20, 50, 170, 0],
        "label_style": "meta_label",
        "value_style": "meta_value",
        "guidance_style": "meta_guidance",
        "flow": "stack",
        "reference_bottom": 78,
        "fields": [{"value": "passphrase", "label": "Passphrase"}],
    }
    (tmp_path / "style.json").write_text(json.dumps(style))

    with pytest.raises(ValueError, match=r"(?s)metadata\.flow: .*no longer read.*'content'"):
        load_design_style(tmp_path)
