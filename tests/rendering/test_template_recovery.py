"""Recovery text wraps and paginates without losing words or fallback data."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from itertools import pairwise

import pytest
from pypdf import PdfReader

from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf import document_inputs, engine
from ethernity.render.direct_pdf.artwork import Artwork, document_values
from ethernity.render.direct_pdf.components import TextBoxPlan
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.metadata import recovery_fields
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.template import Template
from ethernity.render.types import FallbackSection
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.template_samples import DESIGNS, SIZES, inputs_for

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

A5 = PaperSize("A5", "A5", 148, 210)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (SIZES[1], SIZES[-1]), ids=lambda size: size.name)
@pytest.mark.parametrize(
    "phrase",
    (
        " ".join(f"word{index}" for index in range(24)),
        '  leading spaces\tquotes " and unicode \u00e9\n' * 40,
        "x" * 1500,
    ),
)
def test_passphrase_wrapping_and_continuations_are_lossless(tmp_path, design, phrase, size):
    inputs = inputs_for(tmp_path, design, "recovery", phrase=phrase, size=size)
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="passphrase")
    if design in {"archive", "ledger", "maritime"}:
        for page in PdfReader(inputs.output_path).pages:
            assert len(re.findall(r"\bPAGE \d+ / \d+\b", page.extract_text().upper())) == 1


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (SIZES[0], SIZES[-1]), ids=lambda size: size.name)
def test_large_fallback_has_no_missing_or_repeated_data(tmp_path, design, size):
    inputs = inputs_for(tmp_path, design, "recovery", payload_size=16000, size=size)
    result = render_frames_to_pdf(inputs)
    assert result.document_summary.page_count > 1
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="large fallback")


def _page_values(inputs, number):
    """Return what a recovery page prints besides its fallback lines."""
    context = document_inputs.build_document_render_context(inputs, doc_type="recovery")
    fields = recovery_fields(inputs.recovery_meta, single_line_passphrase=False)
    return {
        **document_values(context),
        **fields.values(),
        "print_mode": inputs.recovery_meta.passphrase_print_mode,
        "page": f"Page {number} / 9",
        "page_number": number,
        "page_count": 9,
    }


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (SIZES[0], A5, SIZES[-1]), ids=lambda size: size.name)
def test_five_digit_fallback_number_fits_without_overlapping_payload(tmp_path, design, size):
    inputs = inputs_for(tmp_path, design, "recovery", size=size)
    template = load_page_template(design, size)
    painter = Artwork(
        build_document_surface(inputs), template, PdfRect(0, 0, size.width_mm, size.height_mm)
    )
    document = template.document("recovery")
    values = _page_values(inputs, 2)
    place = painter.rows_place(document.page(2), values, prefix="p2")
    row = painter.row_node(
        place, "row", {"payload": "ybnd rfgh jkmn", "number": 50000}, "p2-fallback-0-0-0"
    )

    plans = painter.paint_plans(document.page(2), values, prefix="p2", rows=(row,))

    texts = [p for p in plans if isinstance(p, TextBoxPlan) and "-fallback-0-0-0" in p.component_id]
    assert any(p.lines[0].text.startswith("50000.") for p in texts)
    assert all(not p.layout.overflow for p in texts)
    number = next((p for p in texts if p.lines[0].text == "50000."), None)
    if number is not None:
        payload = next(p for p in texts if p.lines[0].text == "ybnd rfgh jkmn")
        assert number.rect.right_mm < payload.rect.x_mm


def _forge(change):
    """Return Forge on A4 with its recovery document changed."""
    data = load_page_template("forge", SIZES[0]).model_dump()
    change(data["documents"]["recovery"])
    return Template.model_validate_json(json.dumps(data))


def test_lines_of_a_row_stand_side_by_side_in_columns_of_one_width(tmp_path):
    inputs = inputs_for(tmp_path, "forge", "recovery", payload_size=900)
    plan = engine.plan_document(build_document_surface(inputs), inputs)
    lines = {
        p.component_id: p.rect
        for p in plan.page_plans[0].plans
        if isinstance(p, TextBoxPlan) and "fallback-line-text" in p.component_id
    }
    left = lines["p1-fallback-0-1-0-fallback-line-text-1"]
    right = lines["p1-fallback-0-1-1-fallback-line-text-1"]

    assert (right.y_mm, right.width_mm) == pytest.approx((left.y_mm, left.width_mm))
    assert right.x_mm > left.right_mm


def test_recovery_page_without_a_stack_for_its_lines_is_refused(tmp_path, monkeypatch):
    def leave_out_rows(document):
        elements = document["continuation"]["elements"]
        document["continuation"]["elements"] = [e for e in elements if e["key"] != "fallback"]

    template = _forge(leave_out_rows)
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)

    with pytest.raises(ValueError, match="p2: this page has no stack that takes rows"):
        render_frames_to_pdf(inputs_for(tmp_path, "forge", "recovery"))


def test_passphrase_page_that_prints_no_passphrase_is_refused(tmp_path, monkeypatch):
    def leave_out_text(document):
        page = document["recovery"]["passphrase"]["page"]
        rule = {"key": "rule", "kind": "rule", "box": [10, 10, 50, 1], "fill": "#000000"}
        page["elements"] = [rule]

    template = _forge(leave_out_text)
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)

    with pytest.raises(ValueError, match="no text that prints {continuation_text}"):
        render_frames_to_pdf(inputs_for(tmp_path, "forge", "recovery"))


MONO = {"family": "Courier", "size_pt": 7, "color": "#000000"}
ROW_MM = 4


def _plain(first=(10, 40, 180, 24), later=None, *, columns=1, gap=0, mono=MONO, row_mm=ROW_MM):
    """Return a recovery document that is only a stack of fallback rows on each page."""

    def page(box):
        line = "{number:02d}. {payload}"
        rows = {
            "title": {"key": "title", "kind": "text", "height": row_mm, "text": "{title}"},
            "row": {"key": "line", "kind": "text", "height": row_mm, "text": line, "max_lines": 1},
        }
        for template in rows.values():
            template["style"] = "mono"
        stack = {"key": "lines", "kind": "stack", "box": list(box), "stack": {"rows": rows}}
        return {"elements": [stack]}

    phrase = {"key": "phrase", "kind": "text", "box": [10, 10, 100, 100], "style": "mono"}
    profile = {"row_height": row_mm, "body_style": "mono", "columns": columns}
    recovery = {
        "first": profile,
        "continuation": profile,
        "section_gap_rows": gap,
        "passphrase": {
            "page": {"elements": [phrase | {"text": "{continuation_text}"}]},
            "style": "mono",
            "guidance_style": "mono",
            "width": 100,
            "height": 20,
        },
    }
    document = {"first": page(first), "continuation": page(later or first), "recovery": recovery}
    template = {"styles": {"mono": mono}, "documents": {"recovery": document}}
    return Template.model_validate_json(json.dumps(template))


def _printed(tmp_path, monkeypatch, template, *payloads, design="archive"):
    """Lay out a recovery document; return its inputs, its plan, and what each page prints.

    A page is a list of (row, column, section, text), a title with no column.
    """
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)
    inputs = inputs_for(tmp_path, design, "recovery")
    frames = tuple(replace(inputs.frames[0], data=payload) for payload in payloads)
    sections = tuple(FallbackSection(f"FRAME {i}", frame) for i, frame in enumerate(frames))
    inputs = replace(inputs, frames=frames, fallback_sections=sections)
    plan = engine.plan_document(build_document_surface(inputs), inputs)
    pages = []
    for page in plan.page_plans:
        found = []
        for text in page.plans:
            name = re.fullmatch(r"p\d+-fallback-(\d+)-(\d+)-(\d+)-(title|line)", text.component_id)
            if name and isinstance(text, TextBoxPlan):
                section, row, column = (int(name[index]) for index in (1, 2, 3))
                column = None if name[4] == "title" else column
                found.append((row, column, section, text.lines[0].text))
        pages.append(found)
    return inputs, plan, pages


def _lines(pages):
    return [text for page in pages for _, column, _, text in page if column is not None]


def _groups(page):
    """Return how many groups each full line of a page holds."""
    return {
        len(text.split(". ", 1)[1].split()) for _, column, _, text in page if column is not None
    }


def _width_for(groups, mono=MONO):
    """Return a width that holds `groups` groups after a two-digit number, and no digit more."""
    character_mm = 0.6 * mono["size_pt"] * 25.4 / 72
    return (len("00. ") + 5 * groups - 1 + 0.5) * character_mm + 0.2


def _payload(pages, section):
    """Return the characters that the pages print for a section, without numbers and spaces."""
    return "".join(
        text.split(". ", 1)[1].replace(" ", "")
        for page in pages
        for _, column, found, text in page
        if column is not None and found == section
    )


@pytest.mark.parametrize("columns", (1, 2))
@pytest.mark.parametrize("gap", (1, 3))
def test_gap_between_sections_is_kept_inside_a_page_and_dropped_at_its_top(
    tmp_path, monkeypatch, columns, gap
):
    payloads = (b"x",) * 5
    _, _, close = _printed(tmp_path, monkeypatch, _plain(columns=columns), *payloads)

    _, plan, pages = _printed(tmp_path, monkeypatch, _plain(columns=columns, gap=gap), *payloads)

    assert _lines(pages) == _lines(close)
    assert len(pages) >= len(close)
    assert plan.fallback_summary.consumed_section_count == 5
    for page in pages:
        assert page[0][0] == 0
        assert page[-1][0] < 24 // ROW_MM
        assert page[-1][1] is not None
        for (row, _, section, _), (next_row, _, next_section, _) in pairwise(page):
            if section != next_section:
                assert next_row - row == gap + 1


def test_numbers_continue_over_pages_and_a_title_stays_with_its_first_line(tmp_path, monkeypatch):
    template = _plain((10, 40, 180, 12))

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 600, b"y" * 600)

    assert len(pages) > 4
    number = 0
    for page in pages:
        for index, (row, column, _, text) in enumerate(page):
            assert row == index
            if column is None:
                number = 0
                assert index + 1 < len(page)
                assert not text[0].isdigit()
            else:
                number += 1
                assert text.startswith(f"{number:02d}. ")


def test_title_that_would_end_a_page_starts_the_next_one(tmp_path, monkeypatch):
    whole = _plain((10, 40, 180, 80))
    _, _, (only,) = _printed(tmp_path, monkeypatch, whole, b"first")
    template = _plain((10, 40, 180, (len(only) + 1) * ROW_MM))

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"first", b"second")

    assert len(pages[0]) == len(only)
    assert [column for _, column, _, _ in pages[1][:2]] == [None, 0]
    assert pages[1][1][3].startswith("01. ")


def test_page_that_cannot_keep_a_title_with_its_first_line_is_refused(tmp_path, monkeypatch):
    template = _plain((10, 40, 180, ROW_MM))

    with pytest.raises(
        ValueError,
        match="fallback: page 1 cannot keep p1-fallback-0-0-0-title with the row after it",
    ):
        _printed(tmp_path, monkeypatch, template, b"x")


def test_page_without_room_for_a_row_is_refused(tmp_path, monkeypatch):
    template = _plain((10, 40, 180, ROW_MM - 1))

    with pytest.raises(ValueError, match="fallback: page 1 has no room for p1-fallback-0-0-0"):
        _printed(tmp_path, monkeypatch, template, b"x")


@pytest.mark.parametrize("width", (140, 190))
def test_each_page_holds_the_rows_its_stack_has_room_for(tmp_path, monkeypatch, width):
    template = _plain((10, 50, width, 30), (10, 40, width, 43))

    inputs, plan, pages = _printed(tmp_path, monkeypatch, template, b"x" * 4000)

    assert [len(page) for page in pages[:-1]] == [7, *[10] * (len(pages) - 2)]
    assert {len(line) for line in _lines(pages[:1])} == {len(_lines(pages)[0])}
    frame = inputs.frames[0]
    assert _payload(pages, 0) == encode_zbase32(encode_frame(frame))
    assert plan.fallback_summary.emitted_line_count == len(_lines(pages))


def test_wider_rows_hold_longer_lines_on_fewer_pages(tmp_path, monkeypatch):
    narrow = _printed(tmp_path, monkeypatch, _plain((10, 50, 140, 100)), b"x" * 4000)[2]
    wide = _printed(tmp_path, monkeypatch, _plain((10, 50, 190, 100)), b"x" * 4000)[2]

    assert len(_lines(wide)[0]) > len(_lines(narrow)[0])
    assert len(wide) < len(narrow)


def test_wider_later_pages_print_longer_lines_and_lose_nothing(tmp_path, monkeypatch):
    template = _plain((10, 50, 120, 60), (10, 40, 190, 80))

    inputs, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 4000)

    assert len(pages) > 1
    first = {len(text) for text in _lines(pages[:1])}
    later = {len(text) for text in _lines(pages[1:-1])}
    assert len(first) == len(later) == 1
    assert max(later) > max(first)
    assert _payload(pages, 0) == encode_zbase32(encode_frame(inputs.frames[0]))


def test_longer_numbers_make_shorter_lines_on_the_pages_that_print_them(tmp_path, monkeypatch):
    template = _plain((10, 40, _width_for(16), 80))

    inputs, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 12_000)

    numbers = [int(text.split(". ")[0]) for text in _lines(pages)]
    assert numbers == list(range(1, len(numbers) + 1))
    assert numbers[-1] >= 100 > len(pages[0])
    assert [_groups(page) for page in pages[:-1]] == [{16}, *[{15}] * (len(pages) - 2)]
    assert _payload(pages, 0) == encode_zbase32(encode_frame(inputs.frames[0]))


def test_first_page_with_longer_numbers_prints_shorter_lines(tmp_path, monkeypatch):
    small = MONO | {"size_pt": 6}
    rows = 105
    template = _plain((10, 10, _width_for(20, small), rows * 2.6), mono=small, row_mm=2.6)
    sparse = _printed(tmp_path, monkeypatch, template, b"s" * 3_000)[2]

    dense = _printed(tmp_path, monkeypatch, template, b"d" * 12_000)[2]

    assert len(sparse[0]) < 100 <= len(dense[0]) == rows
    assert _groups(sparse[0][:-1]) == {20}
    assert _groups(dense[0]) == {19}


def test_number_in_a_text_of_its_own_leaves_the_lines_their_length(tmp_path, monkeypatch):
    def separate(document):
        for page in (document["first"], document["continuation"]):
            (stack,) = page["elements"]
            line = stack["stack"]["rows"]["row"]
            number = line | {"key": "number", "width": 12, "text": "{number:02d}.", "fit": "shrink"}
            payload = line | {"width": "fill", "text": "{payload}"}
            stack["stack"]["rows"]["row"] = {
                "key": "line",
                "kind": "stack",
                "height": ROW_MM,
                "stack": {"direction": "across", "children": [number, payload]},
            }

    data = json.loads(_plain((10, 40, 120, 80)).model_dump_json())
    separate(data["documents"]["recovery"])
    template = Template.model_validate_json(json.dumps(data))
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)
    inputs = inputs_for(tmp_path, "archive", "recovery", payload_size=10_000)

    plan = engine.plan_document(build_document_surface(inputs), inputs)

    lines = plan.fallback_summary.emitted_fallback_lines
    assert len(lines) > 100
    assert len({len(line) for line in lines[:-1]}) == 1


def test_first_page_of_a_design_that_says_so_takes_one_section(tmp_path, monkeypatch):
    template = _plain((10, 40, 180, 80), columns=2)

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"x", b"y", b"z", design="forge")

    assert [{section for _, _, section, _ in page} for page in pages] == [{0}, {1, 2}]
    assert [column for _, column, _, _ in pages[1]] == [None, 0, None, 0]
