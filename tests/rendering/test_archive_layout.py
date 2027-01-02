"""Archive QR positions and sizes on partial pages and sheets with varying payloads."""

import pytest

from tests.support.documents import document, lay_out_document, layout_faults, with_codes
from tests.support.samples import A4, A5, LETTER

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
        (A4, 12, 3, 51),
        (LETTER, 12, 3, 48),
        (A5, 4, 2, 60),
    ),
    ids=("A4", "LETTER", "A5"),
)
@pytest.mark.parametrize("kind", ("main", "kit"))
def test_archive_partial_pages_keep_full_grid_positions(
    tmp_path, paper, capacity, columns, min_qr_mm, kind
):
    inputs = document(tmp_path, "archive", kind, paper=paper)
    count = capacity * 2 + columns + 1
    layout = lay_out_document(with_codes(inputs, count)).report
    assert layout_faults(layout) == []
    if kind == "main":
        assert_instructions_above_divider(layout.pages[0])
    first, full, partial = [qr_rects(page) for page in layout.pages[:3]]
    assert len(first) == len(full) == capacity
    assert partial == full[: columns + 1]
    assert len({round(rect.x_mm, 3) for rect in first}) == columns
    assert len({round(rect.y_mm, 3) for rect in first}) == capacity // columns
    assert all(rect.width_mm >= min_qr_mm - 0.01 for rect in (*first, *full, *partial))

    short = with_codes(inputs, 2)
    assert qr_rects(lay_out_document(short).report.pages[0]) == first[:2]


@pytest.mark.parametrize(
    "paper,min_qr_mm", ((A4, 60), (LETTER, 56), (A5, 50)), ids=("A4", "LETTER", "A5")
)
@pytest.mark.parametrize("payload_size", (256, 1024))
def test_archive_sheets_use_the_available_qr_area(tmp_path, paper, min_qr_mm, payload_size):
    # Both Archive sheets use one layout. Their wording is checked on the approved PDFs.
    inputs = document(tmp_path, "archive", "shard", paper=paper, payload_size=payload_size)
    layout = lay_out_document(inputs).report
    assert layout_faults(layout) == []
    (page,) = layout.pages
    (qr,) = qr_rects(page)
    assert qr.width_mm >= min_qr_mm
    components = page.components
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
    if paper != A5:
        instructions = next(
            c.rect
            for c in components
            if c.component_type == "panel" and "instructions" in c.component_id
        )
        frame = next(c.rect for c in components if c.component_id.endswith("qr-0-0-frame"))
        assert frame.y_mm - instructions.bottom_mm == pytest.approx(fallback.y_mm - frame.bottom_mm)
        assert qr.y_mm + qr.height_mm / 2 == pytest.approx(
            (instructions.bottom_mm + fallback.y_mm) / 2
        )
