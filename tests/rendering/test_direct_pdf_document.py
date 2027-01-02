"""Progress, failure safety and dates on documents sent to the public renderer."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf.surface import FpdfSurface
from tests.support.documents import document


def test_qr_document_without_frames_is_refused(tmp_path):
    inputs = document(tmp_path, "archive", "main")
    with pytest.raises(ValueError, match="frames cannot be empty"):
        render_frames_to_pdf(replace(inputs, frames=()))


def test_cancel_before_saving_preserves_the_previous_pdf(tmp_path):
    inputs = document(tmp_path, "forge", "kit_index")
    events = []
    render_frames_to_pdf(replace(inputs, on_page=lambda *event: events.append(event)))
    assert events == [("kit_index", 0, 1), ("kit_index", 1, 1)]
    saved = PdfReader(inputs.output_path)
    assert len(saved.pages) == 1
    assert saved.metadata.creation_date == datetime(2026, 7, 6, 12, tzinfo=UTC)
    original = inputs.output_path.read_bytes()

    def cancel(kind, page, total):
        if page == total:
            raise InterruptedError("stop rendering")

    with pytest.raises(InterruptedError, match="stop rendering"):
        render_frames_to_pdf(replace(inputs, on_page=cancel, context={"doc_id": "aa" * 8}))
    assert inputs.output_path.read_bytes() == original


def test_failed_paint_preserves_existing_output(tmp_path, monkeypatch):
    inputs = document(tmp_path, "forge", "kit_index")
    inputs.output_path.write_bytes(b"previous output")

    def fail(*args, **kwargs):
        raise RuntimeError("paint failed")

    monkeypatch.setattr(FpdfSurface, "draw_text", fail)
    with pytest.raises(RuntimeError, match="paint failed"):
        render_frames_to_pdf(inputs)
    assert inputs.output_path.read_bytes() == b"previous output"


@pytest.mark.parametrize(
    ("created", "expected"),
    (
        (date(2026, 7, 6), datetime(2026, 7, 6, tzinfo=UTC)),
        (
            datetime(2026, 7, 6, 14, tzinfo=timezone(timedelta(hours=2))),
            datetime(2026, 7, 6, 12, tzinfo=UTC),
        ),
    ),
)
def test_explicit_creation_date_reaches_emitted_pdf(tmp_path, created, expected):
    inputs = document(tmp_path, "forge", "kit_index")
    context = {**inputs.context, "created_timestamp_utc": created}
    render_frames_to_pdf(replace(inputs, context=context))
    assert PdfReader(inputs.output_path).metadata.creation_date == expected
