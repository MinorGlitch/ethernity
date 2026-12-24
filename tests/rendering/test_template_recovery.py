"""Recovery text wraps and paginates without losing words or fallback data."""

from __future__ import annotations

import json
import re

import pytest
from pypdf import PdfReader

from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf import document_inputs, engine, fallback_layout
from ethernity.render.direct_pdf.artwork import Artwork, document_values
from ethernity.render.direct_pdf.artwork_recovery import fallback_page_plans
from ethernity.render.direct_pdf.components import TextBoxPlan
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.metadata import recovery_fields
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.template import Template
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
    row = fallback_layout.FallbackPageEntry(
        fallback_layout.FallbackLineEntry(0, 50000, "ybnd rfgh jkmn"), 0, 50000
    )
    document = template.document("recovery")
    assert document.recovery is not None

    plans = fallback_page_plans(
        painter,
        document.page(2),
        document.recovery.continuation,
        _page_values(inputs, 2),
        fallback_layout.FallbackPage(2, (row,)),
    )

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
