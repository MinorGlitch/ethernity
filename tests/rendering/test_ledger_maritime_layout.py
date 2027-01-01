"""Shared layout corrections retain each design's artwork and recoverable content."""

from dataclasses import replace

import pytest

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import sample_document
from tests.support.samples import PAPER_NAMES, SHARD_KINDS

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

DESIGNS = ("ledger", "maritime")


def images(page):
    return [c.rect for c in page.components if c.component_type == "image"]


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_qr_pages_keep_large_sequential_slots_and_first_page_instructions(
    printed_sample, design, paper
):
    columns, rows = (2, 2) if paper == "A5" else (3, 4)
    for kind in ("main", "kit"):
        sample = printed_sample(design, kind, paper)
        result, texts = sample.result, sample.texts
        qr_pages = [page for page in result.layout_report.pages if images(page)]
        first = images(qr_pages[0])
        assert len(first) == columns * rows, kind
        assert len({round(r.x_mm, 3) for r in first}) == columns, kind
        assert len({round(r.y_mm, 3) for r in first}) == rows, kind
        minimum = 59 if paper == "A5" else 48
        assert min(r.width_mm for r in first) >= minimum, kind
        for page in qr_pages[1:]:
            actual = images(page)
            assert len(actual) <= len(first), kind
            # Continuation headers are shorter; retain every column and row offset.
            for slot, original in zip(actual, first, strict=False):
                assert slot.x_mm == pytest.approx(original.x_mm), kind
                assert slot.y_mm - actual[0].y_mm == pytest.approx(original.y_mm - first[0].y_mm), (
                    kind
                )
        if kind == "main":
            assert "Scan every QR code" in texts[0]
            assert "type every line of the recovery document" in texts[0]
            assert all("Scan every QR code" not in text for text in texts[1:])


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_shards_share_layout_identity_cards_and_centered_qrs(printed_sample, design, paper):
    for kind in SHARD_KINDS:
        sample = printed_sample(design, kind, paper)
        result, texts = sample.result, sample.texts
        assert len(texts) == 1, kind
        assert texts[0].count("PAGE 1 / 1") == 1, kind
        assert "1 / 3" in texts[0], kind
        assert "Shard 1 of 3" not in texts[0], kind
        assert "Signing key shard 1 of 3" not in texts[0], kind
        assert "MANUAL FALLBACK" not in texts[0], kind
        assert "RAW TEXT FALLBACK" not in texts[0], kind
        page = result.layout_report.pages[0]
        fallback = next(c.rect for c in page.components if c.component_id.endswith("-sheet-panel"))
        assert "SHARD PAYLOAD" in texts[0], kind
        if paper != "A5":
            instruction_card = next(
                c.rect
                for c in page.components
                if c.component_type == "panel" and "instructions" in c.component_id
            )
            qr = next(c.rect for c in page.components if c.component_id.endswith("-qr-0-frame"))
            assert qr.y_mm - instruction_card.bottom_mm == pytest.approx(
                fallback.y_mm - qr.bottom_mm
            ), kind


@pytest.mark.parametrize("kind", ("main", "recovery", "shard"))
@pytest.mark.parametrize("design", DESIGNS)
def test_header_values_of_small_pages_stand_clear_of_their_box(printed_sample, design, kind):
    """A value that ends on the border of its box looks cut off by it."""
    result = printed_sample(design, kind, "A5").result
    values = 0
    for page in result.layout_report.pages:
        parts = {c.component_id: c for c in page.components}
        for key, value in parts.items():
            box = parts.get(key.replace("-meta-value-", "-meta-rule-"))
            if "-meta-value-" not in key or box is None:
                continue
            label = parts[key.replace("-meta-value-", "-meta-label-")]
            assert box.rect.right_mm - value.used_rect.right_mm >= 0.75
            assert value.used_rect.x_mm - label.used_rect.right_mm >= 0.75
            assert value.font_size_pt >= 6.5
            values += 1
    assert values >= 2 * len(result.layout_report.pages)


@pytest.mark.parametrize("design", DESIGNS)
def test_dense_serif_sheet_heading_has_its_own_height(tmp_path, design):
    inputs = sample_document(tmp_path / "dense.pdf", design, "shard", "A5")
    frame = replace(inputs.frames[0], data=b"s" * 2048)
    inputs = replace(
        inputs,
        frames=(frame,),
        fallback_sections=(replace(inputs.fallback_sections[0], frame=frame),),
    )
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="Dense serif shard")
    assert result.document_summary.page_count == 1
    page = result.layout_report.pages[0]
    title = next(c for c in page.components if c.component_id.endswith("-fallback-0-title"))
    row = next(c for c in page.components if c.component_id.endswith("-fallback-1-words"))
    assert title.rect.height_mm > row.rect.height_mm
    assert title.rect.bottom_mm <= row.rect.y_mm + 1e-6
