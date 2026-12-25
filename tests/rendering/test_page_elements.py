"""The elements of a page, asked for before a document exists."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from scripts import render_visual_baselines as baselines

from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import (
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.designs import list_design_definitions
from tests.rendering.external_design import A4, INK, QR, write_design
from tests.rendering.test_template_grid import with_codes

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

A5 = PaperSize("A5", "A5", 148, 210)
LETTER = PaperSize("LETTER", "Letter", 215.9, 279.4)
DESIGNS = tuple(list_design_definitions())
TITLE = {"key": "title", "kind": "text", "box": [20, 20, 170, 8], "style": "body"}
SHEETS = ("shard", "signing_key_shard")


def by_key(page):
    return {element.key.split("-", 1)[1]: element for element in page.elements}


def place(rect):
    return pytest.approx((rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm), abs=0.01)


@pytest.mark.parametrize("size", (A4, A5), ids=("A4", "A5"))
@pytest.mark.parametrize("kind", ("main", "kit"))
@pytest.mark.parametrize("design", DESIGNS)
def test_elements_of_a_page_of_codes_are_where_they_are_printed(tmp_path, design, kind, size):
    codes = plan_qr_pages(design, size, kind).first.capacity + 1
    case = baselines.VisualBaselineCase(design, kind, size.name, size)
    report = tmp_path / "layout.json"
    inputs = with_codes(baselines.build_sample_inputs(case, tmp_path / "document.pdf"), codes)
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=report))
    printed = json.loads(report.read_text())["pages"]

    for number in (1, 2):
        parts = {part["component_id"]: part["rect"] for part in printed[number - 1]["components"]}
        page = plan_page_elements(
            design, size, kind, page_number=number, page_count=len(printed), codes=codes
        )

        assert page.role == ("first", "later")[number - 1]
        assert len(page.elements) > 5
        for element in page.elements:
            rect = parts[element.key]
            assert place(element.rect) == tuple(
                rect[side] for side in ("x_mm", "y_mm", "width_mm", "height_mm")
            ), element.key


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("kind", ("main", "kit"))
@pytest.mark.parametrize("design", DESIGNS)
def test_page_shows_the_codes_that_its_document_is_cut_into(design, kind, size):
    pages = plan_qr_pages(design, size, kind)

    def squares(number, codes):
        page = plan_page_elements(design, size, kind, page_number=number, codes=codes)
        shown = [element for element in page.elements if element.code is not None]
        assert [element.code for element in shown] == list(range(len(shown)))
        assert {element.kind for element in shown} <= {"image"}
        return [place(element.rect) for element in shown]

    def counted(number, codes):
        return [
            (square.x_mm, square.y_mm, square.width_mm, square.height_mm)
            for square in pages.squares(number, codes)
        ]

    one_more = pages.first.capacity + 1
    assert len(squares(1, None)) == pages.first.capacity
    assert len(squares(2, None)) == pages.later.capacity
    assert squares(1, 1) == counted(1, 1)
    assert squares(1, one_more) == counted(1, one_more)
    assert squares(2, one_more) == counted(2, one_more)
    assert squares(3, one_more) == []


@pytest.mark.parametrize("design", DESIGNS)
def test_pages_after_the_codes_of_a_kit_show_none(design):
    pages = plan_qr_pages(design, A4, "kit")
    assert pages.trailing

    last = plan_page_elements(design, A4, "kit", page_number=3, page_count=3)
    before = plan_page_elements(design, A4, "kit", page_number=3 - pages.trailing, page_count=3)
    unknown = plan_page_elements(design, A4, "kit", page_number=3)

    assert last.role == "trailing"
    assert not any(element.code is not None for element in last.elements)
    assert (before.role, unknown.role) == ("later", "later")
    assert any(element.code is not None for element in before.elements)


@pytest.mark.parametrize("size", (A4, A5), ids=("A4", "A5"))
@pytest.mark.parametrize("kind", SHEETS)
@pytest.mark.parametrize("design", DESIGNS)
def test_sheet_has_its_one_code_and_its_title(design, kind, size):
    words = {"copy_title": "Recovery sheet", "copy_title_upper": "RECOVERY SHEET"}

    page = plan_page_elements(design, size, kind, words)

    (code,) = [element for element in page.elements if element.code is not None]
    titles = [
        element
        for element in page.elements
        if {"copy_title", "copy_title_upper"} & set(element.fields)
    ]
    assert code.rect.width_mm == pytest.approx(code.rect.height_mm)
    assert 0 <= code.rect.x_mm and code.rect.right_mm <= size.width_mm
    assert 0 <= code.rect.y_mm and code.rect.bottom_mm <= size.height_mm
    assert titles and all(title.text in words.values() and title.ink for title in titles)


@pytest.mark.parametrize("size", (A4, LETTER), ids=("A4", "Letter"))
@pytest.mark.parametrize("design", ("archive", "ledger", "maritime"))
def test_guide_has_a_rule_across_the_page_below_its_title(design, size):
    page = plan_page_elements(design, size, "recovery")

    title = min(
        (element for element in page.elements if "copy_title_upper" in element.fields),
        key=lambda element: element.rect.y_mm,
    )
    rules = [
        element
        for element in page.elements
        if element.kind == "rule"
        and element.rect.width_mm >= size.width_mm * 0.6
        and title.rect.y_mm < element.rect.y_mm < size.height_mm * 0.3
    ]
    assert rules and all(rule.fill for rule in rules)


def test_text_says_its_words_when_all_of_them_are_given(tmp_path):
    design = write_design(
        tmp_path,
        [
            TITLE | {"text": "{copy_title_upper} of {doc_id}"},
            TITLE | {"key": "plain", "box": [20, 40, 170, 8], "text": "Keep this page"},
            QR,
        ],
    )

    some = by_key(plan_page_elements(design, A4, "main", {"copy_title_upper": "BACKUP"}))
    every = by_key(
        plan_page_elements(design, A4, "main", {"copy_title_upper": "BACKUP", "doc_id": "ab12"})
    )

    assert some["title"].fields == ("copy_title_upper", "doc_id")
    assert (some["title"].text, every["title"].text) == (None, "BACKUP of ab12")
    assert (some["title"].ink, some["title"].kind) == (INK, "text")
    assert place(some["title"].rect) == (20, 20, 170, 8)
    assert (some["plain"].fields, some["plain"].text) == ((), "Keep this page")
    assert (some["code"].code, some["code"].kind) == (0, "image")
    assert place(some["code"].rect) == (60, 200, 80, 80)


def test_element_shown_with_a_word_is_left_out_while_the_word_is_not_given(tmp_path):
    design = write_design(
        tmp_path,
        [
            TITLE | {"text": "{copy_subtitle}", "visible": "copy_subtitle"},
            TITLE | {"key": "always", "box": [20, 40, 170, 8], "text": "{copy_subtitle}"},
            QR,
        ],
    )

    without = by_key(plan_page_elements(design, A4, "main"))
    with_word = by_key(plan_page_elements(design, A4, "main", {"copy_subtitle": "Second copy"}))

    assert "title" not in without and without["always"].text is None
    assert (with_word["title"].text, with_word["always"].text) == ("Second copy", "Second copy")


def test_number_that_is_not_given_is_laid_out_as_a_number(tmp_path):
    text = "{page_number:02d} of {page_count:02d}, part {segment_count:03d}"
    design = write_design(tmp_path, [TITLE | {"text": text}, QR])

    unknown = by_key(plan_page_elements(design, A4, "main"))
    known = by_key(
        plan_page_elements(design, A4, "main", {"segment_count": 7}, page_number=1, page_count=4)
    )

    assert (unknown["title"].text, known["title"].text) == (None, "01 of 04, part 007")


def test_panel_rule_and_stack_have_their_colours_and_lines_are_left_out(tmp_path):
    stack = {
        "key": "box",
        "kind": "stack",
        "box": [20, 60, 100, 0],
        "fill": "#eeeeee",
        "stack": {
            "padding": [2, 2, 2, 2],
            "children": [{**TITLE, "box": [0, 0, 0, 0], "text": "In"}],
        },
    }
    design = write_design(
        tmp_path,
        [
            {"key": "paper", "kind": "panel", "box": [0, 0, 210, 297], "fill": "#fafafa"},
            {"key": "band", "kind": "panel", "box": [0, 0, 210, 30]}
            | {"fill": "#102030", "stroke": "#000000"},
            {"key": "rule", "kind": "rule", "box": [20, 35, 170, 0.3], "fill": "#405060"},
            {"key": "stroke", "kind": "line", "box": [20, 50, 170, 0.2], "fill": "#405060"}
            | {"line": [20, 50, 190, 50]},
            stack,
            QR,
        ],
    )

    page = plan_page_elements(design, A4, "main")
    parts = by_key(page)

    assert [element.key for element in page.elements] == [
        "p1-paper",
        "p1-band",
        "p1-rule",
        "p1-box",
        "p1-title",
        "p1-code",
    ]
    assert (parts["band"].kind, parts["band"].fill, parts["band"].stroke) == (
        "panel",
        "#102030",
        "#000000",
    )
    assert (parts["rule"].kind, parts["rule"].fill) == ("rule", "#405060")
    assert (parts["box"].kind, parts["box"].fill) == ("panel", "#eeeeee")
    assert parts["box"].rect.y_mm == 60 and parts["box"].rect.height_mm > 4
    assert parts["title"].rect.y_mm == pytest.approx(62)


def test_page_that_cannot_be_is_refused(tmp_path):
    design = write_design(tmp_path, [TITLE | {"text": "{copy_title:d}"}, QR])

    with pytest.raises(ValueError, match="there is no page 0"):
        plan_page_elements("archive", A4, "main", page_number=0)
    with pytest.raises(ValueError, match="there is no page 4 of 3"):
        plan_page_elements("archive", A4, "main", page_number=4, page_count=3)
    with pytest.raises(ValueError, match="does not support 'recovery'"):
        plan_page_elements(design, A4, "recovery")
    with pytest.raises(ValueError, match="page size|at least|support"):
        plan_page_elements("archive", PaperSize("CUSTOM", "Custom", 100, 140), "main")
    with pytest.raises(ValueError, match="design 'external', document 'main', paper A4.*page 1"):
        plan_page_elements(design, A4, "main", {"copy_title": "words"})
