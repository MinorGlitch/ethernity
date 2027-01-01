# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

from dataclasses import replace

import pytest
from pypdf import PdfWriter

from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderResult
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import document


def test_a_missing_result_or_summary_fails_before_reading_any_file(tmp_path):
    inputs = document(tmp_path, "sentinel", "main")
    with pytest.raises(RenderValidationError, match="did not return RenderResult"):
        validate_rendered_pdf_document(inputs=inputs, result=None, document_label="backup")
    with pytest.raises(RenderValidationError, match="missing rendered document summary"):
        validate_rendered_pdf_document(
            inputs=inputs, result=RenderResult(), document_label="backup"
        )


def test_a_guide_requires_a_complete_fallback_before_its_layout_is_checked(rendered_sample):
    inputs, result = rendered_sample("sentinel", "recovery")
    # Introduce faults from the innermost check outwards. A bad layout must not
    # hide a missing fallback, or a missing file mask a wrong frame digest.
    summary = result.document_summary
    assert summary is not None
    missing = replace(
        result,
        document_summary=replace(summary, fallback_summary=None),
        fallback_summary=None,
        layout_report=None,
    )
    with pytest.raises(RenderValidationError, match="missing fallback render summary"):
        validate_rendered_pdf_document(inputs=inputs, result=missing, document_label="guide")

    # The document summary takes precedence over the standalone fallback.
    assert summary.fallback_summary is not None
    stale = replace(summary.fallback_summary, fully_consumed=False)
    with pytest.raises(RenderValidationError, match="layout report"):
        validate_rendered_pdf_document(
            inputs=inputs,
            result=replace(result, fallback_summary=stale, layout_report=None),
            document_label="guide",
        )

    # The summary claims text was printed, but the file has only a blank page.
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.write(inputs.output_path)
    with pytest.raises(RenderValidationError, match="fallback"):
        validate_rendered_pdf_document(
            inputs=inputs, result=replace(result, layout_report=None), document_label="guide"
        )
    inputs.output_path.unlink()
    with pytest.raises(RenderValidationError, match="invalid"):
        validate_rendered_pdf_document(inputs=inputs, result=missing, document_label="guide")
    wrong = replace(summary, frame_digests=("wrong",))
    with pytest.raises(RenderValidationError, match="frame digests"):
        validate_rendered_pdf_document(
            inputs=inputs, result=replace(result, document_summary=wrong), document_label="guide"
        )


def test_inventory_must_contain_the_requested_rows(printed_sample):
    sample = printed_sample("sentinel", "kit_index", "A4")
    with pytest.raises(RenderValidationError, match="missing expected inventory rows"):
        validate_rendered_pdf_document(
            inputs=sample.inputs,
            result=sample.result,
            document_label="kit index",
            expected_text=("MISSING-ROW-01",),
        )
