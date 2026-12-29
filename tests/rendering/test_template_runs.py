"""Text elements whose runs have their own styles."""

from __future__ import annotations

import json
from dataclasses import replace
from functools import partial

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf.artwork import Artwork
from ethernity.render.direct_pdf.artwork_inventory import inventory_document
from ethernity.render.direct_pdf.assets import packaged_direct_pdf_assets
from ethernity.render.direct_pdf.components import TextAlign, TextBox
from ethernity.render.direct_pdf.document_inputs import build_document_render_context
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitPolicy
from ethernity.render.direct_pdf.text_runs import RunsBox, StyledRun
from ethernity.render.direct_pdf.types import PdfRect, TextStyle
from ethernity.render.errors import RenderValidationError
from ethernity.render.template import LayoutElement, Template
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import (
    QR,
    STYLES,
    edges,
    inputs_for,
    load_elements,
    plan_elements,
    render_elements,
)
from tests.support.samples import A4, LETTER

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

QUORUM = [{"text": "2", "style": "numeral"}, {"text": " of "}, {"text": "3", "style": "numeral"}]


def text(runs, *, box=(20, 30, 80, 40), **settings):
    return {
        "key": "note",
        "kind": "text",
        "box": list(box),
        "style": "body",
        "runs": runs,
        **settings,
    }


def lines(plan) -> list[str]:
    """Join the pieces that share a baseline."""
    joined: dict[float, str] = {}
    for piece in plan.placed_text:
        joined[piece.baseline_y_mm] = joined.get(piece.baseline_y_mm, "") + piece.text
    return list(joined.values())


@pytest.fixture
def surface():
    surface = FpdfSurface(page_width_mm=210, page_height_mm=297)
    packaged_direct_pdf_assets().register_fonts(surface)
    return surface


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (text(QUORUM, text="2 of 3"), "either as text or as runs"),
        ({**text(QUORUM), "kind": "panel", "fill": "#ffffff"}, "only a text element has runs"),
        (text(QUORUM, metadata="recovery_quorum"), "recovery value is printed as text"),
        (
            text([{"text": "{number:02d}. "}, {"text": "x"}]),
            "a fallback line is printed by the lines of a stack",
        ),
        (text([{"text": "{payload}"}]), "a fallback line is printed by the lines of a stack"),
        (text([{"text": ""}]), "text"),
        (text([{"style": "strong"}]), "text"),
        (text([{"text": "x", "size": 9}]), "size"),
        (text([{"text": "x", "style": "loud"}]), "unknown text style: loud"),
        (text(QUORUM, style=None), "requires a named style"),
        (text(["2 of 3"]), "runs"),
    ),
)
def test_impossible_runs_are_rejected_when_the_design_loads(tmp_path, element, message):
    with pytest.raises(ValueError, match=message) as caught:
        load_elements(tmp_path, element)
    assert "element 'note'" in str(caught.value)


def _one_run_cases():
    """Vary the fit, the font and the alignment one at a time: the code never joins them."""
    fail, wrap, shrink = TextFitPolicy.FAIL, TextFitPolicy.WRAP, TextFitPolicy.SHRINK
    left, center, right = TextAlign.LEFT, TextAlign.CENTER, TextAlign.RIGHT
    printed = {"line": "One line", "lines": "Two\nlines", "outer-spaces": "  spaces  in "}
    texts = printed | {"empty-line": "gap\n\nbelow gap", "blank": "  ", "blank-lines": " \n "}
    settings = (
        (fail, left, "Helvetica", texts),
        (wrap, left, "Helvetica", texts),
        (shrink, left, "Helvetica", texts),
        (wrap, left, "Public Sans", texts),
        (wrap, center, "Helvetica", printed),
        (wrap, right, "Helvetica", printed),
    )
    return [
        pytest.param(
            policy, align, family, words, id=f"{policy.value}-{align.value}-{family}-{name}"
        )
        for policy, align, family, some in settings
        for name, words in some.items()
    ]


@pytest.mark.parametrize(("policy", "align", "family", "words"), _one_run_cases())
def test_one_run_is_printed_like_plain_text(surface, policy, align, family, words):
    style = TextStyle(family, 13, char_spacing_pt=0.4)
    rect = PdfRect(10, 20, 30, 30)
    settings = {"policy": policy, "align": align, "min_size_pt": 6}

    plain = TextBox("a", words, style, **settings).plan(surface, rect)
    runs = RunsBox("a", (StyledRun(words, style),), **settings).plan(surface, rect)

    expected = [piece for piece in plain.placed_text if piece.text]
    assert [(piece.text, piece.style) for piece in runs.placed_text] == [
        (piece.text, piece.style) for piece in expected
    ]
    for piece, other in zip(runs.placed_text, expected, strict=True):
        assert (piece.x_mm, piece.baseline_y_mm, piece.width_mm) == pytest.approx(
            (other.x_mm, other.baseline_y_mm, other.width_mm)
        )
    assert (runs.layout.line_count, runs.layout.font_size_pt) == (
        plain.layout.line_count,
        plain.layout.font_size_pt,
    )


def test_words_wrap_the_same_in_one_run_and_in_many(surface):
    style = TextStyle("Helvetica", 11)
    words = "Keep this sheet where only you can read it, away from the averyverylongwordindeed."
    rect = PdfRect(0, 0, 31, 90)
    whole = RunsBox("a", (StyledRun(words, style),)).plan(surface, rect)
    letters = tuple(StyledRun(letter, style) for letter in words)
    cut = RunsBox("a", letters).plan(surface, rect)
    assert lines(cut) == lines(whole)
    assert edges(cut.layout.used_rect) == pytest.approx(edges(whole.layout.used_rect))


def test_runs_share_a_baseline_and_follow_each_other(tmp_path):
    plan = plan_elements(tmp_path, text(QUORUM, align="center"), QR)["note"]
    two, of, three = plan.placed_text

    assert [piece.text for piece in plan.placed_text] == ["2", " of ", "3"]
    assert two.baseline_y_mm == of.baseline_y_mm == three.baseline_y_mm
    assert of.x_mm == pytest.approx(two.x_mm + two.width_mm)
    assert three.x_mm == pytest.approx(of.x_mm + of.width_mm)
    assert (two.x_mm + three.x_mm + three.width_mm) / 2 == pytest.approx(60)
    assert (two.style.size_pt, of.style.size_pt) == (34, 10)
    assert plan.layout.font_size_pt == 10
    assert plan.layout.used_rect.height_mm > 10


def test_line_break_may_fall_inside_a_run_but_not_between_runs_of_one_word(tmp_path):
    runs = [{"text": "Store it "}, {"text": "off", "style": "strong"}, {"text": "line, always."}]
    plan = plan_elements(tmp_path, text(runs, box=(20, 30, 22, 30), fit="wrap"), QR)["note"]
    assert lines(plan) == ["Store it", "offline,", "always."]
    assert [piece.text for piece in plan.placed_text] == ["Store it", "off", "line,", "always."]
    assert {piece.x_mm for piece in plan.placed_text if piece.text != "line,"} == {20}


def test_only_a_line_with_large_runs_is_tall(tmp_path):
    runs = [{"text": "one\ntwo\n"}, {"text": "3", "style": "numeral"}, {"text": "\nfour\nfive"}]
    plan = plan_elements(tmp_path, text(runs, box=(20, 30, 80, 60)), QR)["note"]
    one, two, three, four, five = (piece.baseline_y_mm for piece in plan.placed_text)
    assert five - four == pytest.approx(two - one)
    assert three - two > 2 * (two - one)


def test_text_that_does_not_fit_fails_with_the_name_of_its_element(tmp_path):
    long = [{"text": "Too long for "}, {"text": "this box", "style": "strong"}]
    with pytest.raises(ValueError, match="max_width_mm.*p1-note"):
        plan_elements(tmp_path, text(long, box=(20, 30, 20, 30)), QR)
    with pytest.raises(ValueError, match="height exceeds.*p1-note"):
        plan_elements(tmp_path, text(long, box=(20, 30, 20, 8), fit="wrap"), QR)
    with pytest.raises(ValueError, match="max_lines.*p1-note"):
        plan_elements(tmp_path, text(long, box=(20, 30, 20, 30), fit="wrap", max_lines=1), QR)
    with pytest.raises(ValueError, match="cannot shrink enough.*p1-note"):
        plan_elements(tmp_path, text(long, box=(20, 30, 9, 4), fit="shrink"), QR)


def test_runs_shrink_together_and_stop_at_the_minimum_of_the_smallest(tmp_path):
    sizes = {
        width: [
            piece.style.size_pt
            for piece in plan_elements(
                tmp_path, text(QUORUM, box=(20, 30, width, 40), fit="shrink", max_lines=1), QR
            )["note"].placed_text
        ]
        for width in (40, 15)
    }
    assert sizes[40] == [34, 10, 34]
    large, small, _ = sizes[15]
    assert 6 <= small < 10
    assert large / small == pytest.approx(3.4, abs=0.01)
    with pytest.raises(ValueError, match="cannot shrink enough"):
        plan_elements(tmp_path, text(QUORUM, box=(20, 30, 10, 40), fit="shrink", max_lines=1), QR)


def test_run_with_an_empty_value_prints_nothing(surface):
    style = TextStyle("Helvetica", 11)
    runs = (StyledRun("a", style), StyledRun("", TextStyle("Times", 40)), StyledRun("b", style))
    plan = RunsBox("a", runs).plan(surface, PdfRect(5, 6, 50, 20))
    assert [piece.text for piece in plan.placed_text] == ["a", "b"]
    assert plan.layout.font_size_pt == 11

    empty = RunsBox("a", (StyledRun("", style),)).plan(surface, PdfRect(5, 6, 50, 20))
    assert empty.placed_text == ()
    assert edges(empty.layout.used_rect) == (5, 6, 5, 6)


@pytest.mark.parametrize("fit", ("fail", "shrink"))
@pytest.mark.parametrize("angle", (0, 30))
def test_runs_of_spaces_only_leave_an_empty_place(tmp_path, fit, angle):
    blank = text([{"text": " "}, {"text": "  ", "style": "strong"}], fit=fit, angle=angle)
    below = text([{"text": "below"}], box=(20, 90, 80, 8)) | {"key": "below"}
    inputs, result = render_elements(tmp_path, blank, below, QR)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")
    assert "below" in PdfReader(inputs.output_path).pages[0].extract_text()


def test_runs_adapt_to_the_paper_groups_and_repeats(tmp_path):
    note = text(QUORUM, box=(5, 5, 40, 20), align="right")
    card = {"key": "card", "kind": "group", "ref": "card", "box": [30, 40, 0, 0]}
    card |= {"repeat": 2, "step": [0, 40]}
    plans = {
        size: plan_elements(tmp_path, card, QR, size=size, components={"card": [note]})
        for size in (A4, LETTER)
    }
    for size, page in plans.items():
        for index in range(2):
            last = page[f"card-{index}-note"].placed_text[-1]
            assert last.x_mm + last.width_mm == pytest.approx(75 * size.width_mm / 210)
            assert last.style.size_pt == 34
    first, second = (plans[LETTER][f"card-{n}-note"].placed_text[0] for n in range(2))
    assert second.baseline_y_mm - first.baseline_y_mm == pytest.approx(40 * 279.4 / 297)


def test_text_after_runs_starts_below_their_last_line(tmp_path):
    runs = text([{"text": "a long heading that "}, {"text": "wraps", "style": "strong"}])
    runs |= {"box": [20, 30, 25, 30], "fit": "wrap"}
    below = text([{"text": "below"}], box=(20, 31, 25, 8), after="note", gap_after=2)
    plans = plan_elements(tmp_path, runs, below | {"key": "below"}, QR)
    assert plans["below"].layout.rect.y_mm == pytest.approx(
        plans["note"].layout.used_rect.bottom_mm + 2
    )


def test_empty_value_takes_no_part_in_shrinking(surface):
    small, tiny, huge = (TextStyle("Helvetica", size) for size in (12, 6, 60))
    rect = PdfRect(5, 6, 30, 10)

    def plan(*runs):
        settings = {"policy": TextFitPolicy.SHRINK, "max_lines": 1}
        return RunsBox("a", runs, **settings).plan(surface, rect)

    words = StyledRun("Somewhat too long", small)
    alone = plan(words)
    assert 6 < alone.layout.font_size_pt < 12
    beside_empty = plan(StyledRun("", tiny), words, StyledRun("", huge))
    assert beside_empty.placed_text == alone.placed_text


def test_narrow_space_between_runs_does_not_stop_the_shrinking(surface):
    label, space = TextStyle("Roboto Mono", 9), TextStyle("Roboto Mono", 6)
    runs = (StyledRun("01", label), StyledRun(" ", space), StyledRun("/ 20", label))

    def plan(width):
        box = RunsBox("a", runs, policy=TextFitPolicy.SHRINK, max_lines=1)
        return box.plan(surface, PdfRect(5, 6, width, 10))

    assert [piece.style.size_pt for piece in plan(30).placed_text] == [9, 6, 9]
    first, gap, last = (piece.style.size_pt for piece in plan(11).placed_text)
    assert 6 <= first == last < 9
    # The space stays at the smallest size that text may have, and never grows.
    assert gap == 6


def test_runs_off_the_page_are_refused(tmp_path):
    with pytest.raises(ValueError, match="component outside page bounds: p1-note"):
        plan_elements(tmp_path, text(QUORUM, box=(180, 30, 40, 20)), QR)


def test_layout_debug_output_lists_the_bounds_of_runs(tmp_path):
    inputs, result = render_elements(tmp_path, text(QUORUM), QR)
    debug = tmp_path / "layout.json"
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=debug))
    component = json.loads(debug.read_text())["pages"][0]["components"][0]
    used = result.layout_report.pages[0].components[0].used_rect
    assert component["used_rect"]["right_mm"] == pytest.approx(used.right_mm)
    assert component["rect"]["right_mm"] == pytest.approx(100)
    assert (component["line_count"], component["font_size_pt"]) == (1, 10)


def test_run_printed_differently_than_planned_is_refused(tmp_path, subtests):
    inputs, result = render_elements(tmp_path, text(QUORUM), QR)
    check = partial(validate_rendered_pdf_document, inputs=inputs, document_label="external")
    check(result=result)

    page = result.layout_report.pages[0]
    component = page.components[0]
    first, *others = component.text_lines
    for change in ({"font_size_pt": 33}, {"color": (0, 0, 0)}, {"text": "3"}, {"x_mm": 21}):
        wrong = replace(component, text_lines=(replace(first, **change), *others))
        pages = (replace(page, components=(wrong, *page.components[1:])),)
        report = replace(result.layout_report, pages=pages)
        with subtests.test(**change), pytest.raises(RenderValidationError):
            check(result=replace(result, layout_report=report))


def test_runs_over_a_code_are_refused(tmp_path):
    with pytest.raises(ValueError, match="overlap"):
        plan_elements(tmp_path, QR, text(QUORUM, box=(100, 210, 60, 20)))


def test_rendered_runs_are_real_text_in_their_own_styles(tmp_path):
    runs = [{"text": "Backup "}, {"text": "{doc_id}", "style": "strong"}, {"text": " is safe."}]
    inputs, result = render_elements(tmp_path, text(runs, box=(20, 30, 40, 40), fit="wrap"), QR)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="external")
    printed = PdfReader(inputs.output_path).pages[0].extract_text().split()
    assert printed[0] == "Backup"
    assert printed[-2:] == ["is", "safe."]
    assert "".join(printed[1:-2]) == inputs.context["doc_id"]


def inventory_plans(tmp_path, rows, **roles):
    """Plan an inventory whose page has one stack of these row templates."""
    table = {"key": "table", "kind": "stack", "box": [20, 40, 50, 60], "stack": {"rows": roles}}
    template = Template.model_validate_json(
        json.dumps({"styles": STYLES, "documents": {"kit_index": {"first": {"elements": [table]}}}})
    )
    inputs = inputs_for(tmp_path, "ledger", "kit_index", size=A4)
    inputs = replace(inputs, context={**inputs.context, "inventory_rows": rows})
    painter = Artwork(
        FpdfSurface(page_width_mm=210, page_height_mm=297), template, PdfRect(0, 0, 210, 297)
    )
    return inventory_document(
        painter, inputs, build_document_render_context(inputs, doc_type="kit_index")
    )


def test_inventory_row_grows_with_wrapped_runs(tmp_path):
    runs = [{"text": "{identifier}: ", "style": "strong"}, {"text": "{detail}"}]
    row = text(runs, fit="wrap", min_height=6)
    del row["box"]
    detail = "a detail that needs more than one line in this narrow column"
    rows = [{"component_id": name, "detail": detail} for name in ("ONE", "TWO")]

    ((first, second),) = inventory_plans(tmp_path, rows, row=row)

    assert len(lines(first)) == 3
    assert second.layout.used_rect.y_mm >= first.layout.used_rect.bottom_mm


def test_inventory_draws_an_empty_row_in_each_place_that_is_left(tmp_path):
    row = {"key": "row", "kind": "rule", "fill": "#000000", "height": 25}
    empty = {"key": "blank", "kind": "rule", "fill": "#000000", "height": 10}
    rows = [{"component_id": name, "detail": ""} for name in ("ONE", "TWO", "THREE")]

    first, second = inventory_plans(tmp_path, rows, row=row, empty=empty)

    tops = [[plan.layout.rect.y_mm for plan in page] for page in (first, second)]
    assert tops == [pytest.approx([40, 65, 90]), pytest.approx([40, 65, 75, 85])]
    assert second[2].layout.component_id == "p2-inventory-empty-2-blank"


def test_copy_of_a_template_keeps_its_runs():
    element = LayoutElement.model_validate_json(json.dumps(text(QUORUM)))
    assert LayoutElement.model_validate(element.model_dump()) == element
