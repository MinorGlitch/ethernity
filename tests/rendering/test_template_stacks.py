"""Stacks: elements placed one after another, each after the one before is measured."""

from __future__ import annotations

from functools import partial

import pytest

from ethernity.render.direct_pdf import flow
from tests.support.documents import QR, load_elements, plan_elements
from tests.support.samples import A4, LETTER

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

LONG = "A value that needs more than one line in a column this narrow, and then one more."
LAYOUT = ("direction", "gap", "padding", "align", "justify", "anchor")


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
        (
            {**stack(), "stack": {"gap": 1, "lines": {"style": "body", "title_style": "body"}}},
            "a stack with rows or lines has no gap",
            "facts",
        ),
        (
            {**stack(), "stack": {"gap": 1, "rows": {"row": {**words("row"), "height": 5}}}},
            "a stack with rows or lines has no gap",
            "facts",
        ),
        (stack(words("title"), direction="up"), "direction", "facts"),
        (stack(child(stack(words("title"), key="inner", anchor="bottom"))), "anchored", "facts"),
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


@pytest.mark.parametrize("direction", ("down", "layers"))
def test_stack_inside_a_stack_with_nothing_to_show_is_not_there(tmp_path, direction):
    """A column of facts that a document leaves out takes no room, however deep it lies."""
    absent = words("absent", visible="shard_index")
    inner = child(stack(absent, key="inner", stroke="#000000", min_height=20))
    deep = child(stack(inner, key="deep", gap=1.2)) | {"height": "content"}
    beside = {"box": [40, 0, 30, 6]} if direction == "layers" else {}
    element = stack(words("first"), deep, words("last", **beside), gap=2, direction=direction)

    plans = plan_elements(tmp_path, element, QR)

    first, last = rects(plans, "first", "last")
    assert not {"absent", "inner", "deep"} & set(plans)
    if direction == "down":
        assert last.y_mm == pytest.approx(first.bottom_mm + 2)


ABSENT = {"key": "absent", "kind": "text", "style": "body", "visible": "shard_index"}
EMPTY_COMPONENTS = {
    "hidden-text": [ABSENT | {"text": "Short", "box": [0, 0, 40, 5]}],
    "empty-stack": [
        {
            "key": "inner",
            "kind": "stack",
            "box": [0, 0, 40, 0],
            "stroke": "#000000",
            "min_height": 20,
            "stack": {"children": [ABSENT | {"text": "Short", "fit": "wrap"}]},
        }
    ],
}


@pytest.mark.parametrize("ref", EMPTY_COMPONENTS)
@pytest.mark.parametrize("height", (None, 12), ids=("no-height", "with-a-height"))
def test_component_with_nothing_to_show_in_a_stack_is_not_there(tmp_path, ref, height):
    """A component is left out like a stack: by what its elements show, not by its own size."""
    group = {"key": "grp", "kind": "group", "ref": ref} | ({"height": height} if height else {})
    element = stack(words("first"), group, words("last"), gap=2)

    plans = plan_elements(tmp_path, element, QR, components=EMPTY_COMPONENTS)

    first, last = rects(plans, "first", "last")
    assert not [key for key in plans if "grp" in key or "inner" in key or "absent" in key]
    assert last.y_mm == pytest.approx(first.bottom_mm + 2)


def test_component_with_something_to_show_in_a_stack_keeps_its_room(tmp_path):
    components = {"shown": [words("value", box=[0, 0, 40, 5])]}
    group = {"key": "grp", "kind": "group", "ref": "shown", "height": 12}
    element = stack(words("first"), group, words("last"), gap=2)

    plans = plan_elements(tmp_path, element, QR, components=components)

    first, last = rects(plans, "first", "last")
    assert "grp-0-value" in plans
    assert last.y_mm == pytest.approx(first.bottom_mm + 2 + 12 + 2)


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


def numbered(count, height=10, kept=()):
    """Return rows of one height, each named after the page it is made for and its place there."""

    def make(number, page, position):
        key = f"p{page + 1}-{position}-row-{number}"
        sizing = flow.Sizing(height=height, keep_with_next=number in kept)
        return flow.Leaf(key, sizing, lambda width: flow.Size(0, 0), lambda rect: None)

    return flow.ListRows([partial(make, number) for number in range(count)])


def keys(pages):
    return [[row.key for row in page] for page in pages]


def test_rows_are_cut_into_pages_and_each_is_made_for_its_page():
    pages = flow.break_rows(numbered(10), lambda page: flow.Size(80, 55 if page else 35), "facts")

    assert keys(pages) == [
        [f"p1-{number}-row-{number}" for number in range(3)],
        [f"p2-{number - 3}-row-{number}" for number in range(3, 8)],
        ["p3-0-row-8", "p3-1-row-9"],
    ]


def test_row_that_keeps_with_the_next_one_moves_to_its_page():
    pages = flow.break_rows(numbered(6, kept=(1, 2, 5)), lambda page: flow.Size(80, 35), "facts")

    assert keys(pages) == [
        ["p1-0-row-0"],
        ["p2-0-row-1", "p2-1-row-2", "p2-2-row-3"],
        ["p3-0-row-4", "p3-1-row-5"],
    ]


def test_source_that_ends_a_page_starts_the_next_one():
    class OneEach(flow.ListRows):
        def peek(self, page, position):
            return None if position else super().peek(page, position)

    source = OneEach(numbered(3).makers)

    pages = flow.break_rows(source, lambda page: flow.Size(80, 35), "facts")

    assert keys(pages) == [["p1-0-row-0"], ["p2-0-row-1"], ["p3-0-row-2"]]


@pytest.mark.parametrize(
    "rows,message",
    (
        (numbered(4, 30), "facts: page 2 has no room for p2-0-row-1"),
        (numbered(3, 20, kept=(1,)), "facts: page 2 cannot keep p2-0-row-1 with the row after it"),
    ),
)
def test_rows_that_no_page_can_hold_are_an_error(rows, message):
    with pytest.raises(ValueError, match=message):
        flow.break_rows(rows, lambda page: flow.Size(80, 25 if page else 35), "facts")


def test_room_under_rows_is_counted_in_rows_of_a_height():
    rows = numbered(2).makers
    held = [rows[0](0, 0), rows[1](0, 1)]

    assert flow.spare_rows(held, flow.Size(80, 50), 10) == 3
    assert flow.spare_rows(held, flow.Size(80, 15), 10) == 0
