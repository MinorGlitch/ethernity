"""Archive keeps QR positions stable and shares its header across paper sizes."""

from dataclasses import replace

import pytest
from pypdf import PdfReader

from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.types import FallbackSection
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import sample_document
from tests.support.samples import PAPER_NAMES

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


def qr_rects(page):
    return [c.rect for c in page.components if c.component_type == "image"]


def assert_instructions_above_divider(page):
    instructions = next(c for c in page.components if c.component_id.endswith("-instructions"))
    divider = next(c for c in page.components if c.component_id.endswith(("-qr-rule", "-divider")))
    assert instructions.rect.bottom_mm < divider.rect.y_mm


@pytest.mark.parametrize(
    "paper,capacity,columns,min_qr_mm",
    (
        ("A4", 12, 3, 51),
        ("LETTER", 12, 3, 48),
        ("A5", 4, 2, 60),
    ),
)
@pytest.mark.parametrize("kind", ("main", "kit"))
def test_archive_partial_pages_keep_full_grid_positions(
    tmp_path, paper, capacity, columns, min_qr_mm, kind
):
    inputs = sample_document(tmp_path / "document.pdf", "archive", kind, paper)
    count = capacity * 2 + columns + 1
    frames = tuple(replace(inputs.frames[0], index=i, total=count) for i in range(count))
    inputs = replace(inputs, frames=frames, qr_payloads=tuple(f"code-{i}" for i in range(count)))
    result = render_frames_to_pdf(inputs)
    assert plan_document_summary(inputs) == result.document_summary
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="Archive grid")
    first, full, partial = [qr_rects(page) for page in result.layout_report.pages[:3]]
    assert len(first) == len(full) == capacity
    assert partial == full[: columns + 1]
    assert len({round(rect.x_mm, 3) for rect in first}) == columns
    assert len({round(rect.y_mm, 3) for rect in first}) == capacity // columns
    assert all(rect.width_mm >= min_qr_mm - 0.01 for rect in (*first, *full, *partial))

    short = replace(
        inputs,
        output_path=tmp_path / "short.pdf",
        frames=frames[:2],
        qr_payloads=inputs.qr_payloads[:2],
    )
    short_result = render_frames_to_pdf(short)
    assert qr_rects(short_result.layout_report.pages[0]) == first[:2]
    if kind == "main":
        assert_instructions_above_divider(result.layout_report.pages[0])
        pages = [(p.extract_text() or "") for p in PdfReader(inputs.output_path).pages]
        assert "Scan every QR code" in pages[0]
        assert "type every line of the recovery document" in pages[0]
        assert all("Scan every QR code" not in text for text in pages[1:])


@pytest.mark.parametrize("kind", ("main", "recovery", "shard", "signing_key_shard", "kit"))
def test_archive_a5_metadata(printed_sample, kind):
    sample = printed_sample("archive", kind, "A5")
    for page in sample.result.layout_report.pages:
        metadata = [
            c
            for c in page.components
            if "-identity-" in c.component_id and c.component_id.endswith("meta-value-2")
        ]
        if kind == "kit":
            assert not metadata
        else:
            assert len(metadata) == 1
            assert metadata[0].rect.x_mm > 100
            assert metadata[0].rect.bottom_mm < 28
    for text in sample.texts:
        assert text.count("2026-07-06 12:00 UTC") == (kind != "kit")


@pytest.mark.parametrize("paper,min_qr_mm", (("A4", 60), ("LETTER", 56), ("A5", 50)))
@pytest.mark.parametrize(
    "kind,payload_size", (("shard", 256), ("shard", 1024), ("signing_key_shard", 1024))
)
def test_archive_sheets_use_the_available_qr_area(tmp_path, paper, min_qr_mm, kind, payload_size):
    inputs = sample_document(tmp_path / "doc.pdf", "archive", kind, paper)
    frame = replace(inputs.frames[0], data=b"s" * payload_size)
    inputs = replace(
        inputs, frames=(frame,), fallback_sections=(FallbackSection("SHARD PAYLOAD", frame),)
    )
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="Archive sheet")
    assert len(result.layout_report.pages) == 1
    qr = qr_rects(result.layout_report.pages[0])
    assert len(qr) == 1
    assert qr[0].width_mm >= min_qr_mm
    text = PdfReader(inputs.output_path).pages[0].extract_text() or ""
    assert "Shard 1 of 3" not in text
    assert "Signing key shard 1 of 3" not in text
    assert "RAW TEXT FALLBACK" not in text
    assert "MANUAL FALLBACK" not in text
    assert "SHARD PAYLOAD" in text
    assert "This shard alone cannot recover" in text
    components = result.layout_report.pages[0].components
    fallback = next(c.rect for c in components if c.component_id.endswith("-sheet-panel"))
    contents = [
        c for c in components if "-fallback-" in c.component_id and c.component_type == "text"
    ]
    assert contents
    for content in contents:
        assert content.rect.x_mm - fallback.x_mm >= 2.8
        assert fallback.y_mm < content.rect.y_mm
        assert content.rect.right_mm < fallback.right_mm
        assert content.rect.bottom_mm < fallback.bottom_mm
    assert any(c.text_lines[0].text == "SHARD PAYLOAD" for c in contents)
    numbers = [c for c in contents if c.component_id.endswith("-number")]
    words = [c for c in contents if c.component_id.endswith("-words")]
    assert len(numbers) == len(words) == (len(contents) - 1) // 2
    assert all(c.text_lines[0].text.removesuffix(".").isdigit() for c in numbers)
    if paper == "A5":
        assert text.count("PAGE 1 / 1") == 1
        assert "SHARD" in text
        assert "1 / 3" in text
    else:
        instructions = next(
            c.rect
            for c in components
            if c.component_type == "panel" and "instructions" in c.component_id
        )
        frame = next(c.rect for c in components if c.component_id.endswith("qr-0-0-frame"))
        assert frame.y_mm - instructions.bottom_mm == pytest.approx(fallback.y_mm - frame.bottom_mm)
        assert qr[0].y_mm + qr[0].height_mm / 2 == pytest.approx(
            (instructions.bottom_mm + fallback.y_mm) / 2
        )


@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_archive_recovery_reclaims_space_for_its_metadata(printed_sample, paper):
    sample = printed_sample("archive", "recovery", paper)
    assert all(
        "FALLBACK BLOCKS" not in t and "SECURITY INSTRUCTIONS" not in t for t in sample.texts
    )
    assert all("Verified by:" not in t for t in sample.texts)
    first = sample.result.layout_report.pages[0]
    if paper != "A5":
        phrase = next(
            c
            for c in first.components
            if c.text_metadata and c.text_metadata.role == "recovery_passphrase"
        )
        assert len(phrase.text_lines) <= 4
        assert phrase.rect.bottom_mm < 42
    else:
        cards = [c for c in first.components if "-meta-box-" in c.component_id]
        fields = [c for c in first.components if c.text_metadata is not None]
        assert len(cards) == len(fields) == 2
        assert all(card.rect.y_mm > 40 for card in cards)
        for field in fields:
            assert any(
                card.rect.x_mm < field.rect.x_mm
                and card.rect.y_mm < field.rect.y_mm
                and card.rect.right_mm > field.rect.right_mm
                and card.rect.bottom_mm >= field.rect.bottom_mm
                for card in cards
            )


@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_archive_instruction_cards_keep_consistent_text_insets(printed_sample, paper):
    kinds = (
        ("main", "recovery")
        if paper == "A5"
        else ("main", "recovery", "shard", "signing_key_shard")
    )
    insets = []
    for kind in kinds:
        page = printed_sample("archive", kind, paper).result.layout_report.pages[0]
        card = next(
            c
            for c in page.components
            if c.component_type == "panel" and "instructions" in c.component_id
        )
        body = next(
            c
            for c in page.components
            if c.component_id.endswith(("-instructions", "-instruction-line-0"))
        )
        insets.append(
            (
                body.rect.x_mm - card.rect.x_mm,
                body.rect.y_mm - card.rect.y_mm,
                body.font_size_pt,
            )
        )
        assert body.rect.bottom_mm <= card.rect.bottom_mm, kind
        assert body.rect.right_mm <= card.rect.right_mm, kind
    for actual in insets[1:]:
        assert actual == pytest.approx(insets[0])
