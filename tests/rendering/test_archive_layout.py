"""Archive QR positions and sizes on partial pages and sheets with varying payloads."""

from dataclasses import replace

import pytest

from ethernity.render.types import FallbackSection
from tests.support.documents import lay_out_document, layout_faults, printed_pages, sample_document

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
    if kind == "main":
        layout, pages = printed_pages(inputs)
        assert_instructions_above_divider(layout.pages[0])
        assert "Scan every QR code" in pages[0]
        assert "type every line of the recovery document" in pages[0]
        assert all("Scan every QR code" not in text for text in pages[1:])
    else:
        layout = lay_out_document(inputs).report
        assert layout_faults(layout) == []
    first, full, partial = [qr_rects(page) for page in layout.pages[:3]]
    assert len(first) == len(full) == capacity
    assert partial == full[: columns + 1]
    assert len({round(rect.x_mm, 3) for rect in first}) == columns
    assert len({round(rect.y_mm, 3) for rect in first}) == capacity // columns
    assert all(rect.width_mm >= min_qr_mm - 0.01 for rect in (*first, *full, *partial))

    short = replace(inputs, frames=frames[:2], qr_payloads=inputs.qr_payloads[:2])
    assert qr_rects(lay_out_document(short).report.pages[0]) == first[:2]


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
    layout, (text,) = printed_pages(inputs)
    qr = qr_rects(layout.pages[0])
    assert len(qr) == 1
    assert qr[0].width_mm >= min_qr_mm
    assert "Shard 1 of 3" not in text
    assert "Signing key shard 1 of 3" not in text
    assert "RAW TEXT FALLBACK" not in text
    assert "MANUAL FALLBACK" not in text
    assert "SHARD PAYLOAD" in text
    assert "This shard alone cannot recover" in text
    components = layout.pages[0].components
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
