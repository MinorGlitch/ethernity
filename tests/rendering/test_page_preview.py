"""Compare desk preview geometry with the finished PDF, independent of the layout engine."""

import pypdfium2 as pdfium
import pytest

from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.render.backend_dispatch import render_frames_to_pdf
from tests.support.documents import PrintedSample, document
from tests.support.samples import A5, SHARD_KINDS

KINDS = {
    "main": "backup",
    "recovery": "guide",
    "kit_index": "inventory",
    "shard": "sheet",
    "signing_key_shard": "signing_sheet",
    "kit": "kit",
}


@pytest.mark.parametrize(
    "design,name,paper",
    [
        ("archive", "main", "A4"),
        ("sentinel", "main", "LETTER"),
        ("maritime", "main", "A5"),
        ("ledger", "kit", "A4"),
        ("forge", "recovery", "A5"),
        ("sentinel", "kit_index", "LETTER"),
        ("archive", "shard", "A5"),
        ("forge", "signing_key_shard", "A4"),
    ],
)
def test_preview_matches_printed_pages(tmp_path, printed_sample, design, name, paper):
    if name in SHARD_KINDS and paper == "A5":
        # The preview shows an ordinary sheet. Extra fallback rows on the 900-byte
        # artwork sample shrink the compact QR code to make room.
        inputs = document(tmp_path, design, name, paper=A5)
        sample = PrintedSample(inputs, render_frames_to_pdf(inputs))
    else:
        sample = printed_sample(design, name, paper)
    count = len(sample.inputs.frames) if name in ("main", "kit") else None
    shown = PrintedDocument(KINDS[name], codes=count, sheet=sample.inputs.shard)
    with pdfium.PdfDocument(sample.path) as pdf:
        for index, page in enumerate(pdf):
            preview = page_sketch(design, paper, shown, index + 1, len(pdf))
            width, height = page.get_size()
            assert (preview.width_mm, preview.height_mm) == pytest.approx(
                (width * 25.4 / 72, height * 25.4 / 72), abs=0.1
            )
            if name == "kit" and index == len(pdf) - 1:
                assert not preview.codes
            else:
                assert preview.title in sample.texts[index]
            images = page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
            for box, image in zip(preview.codes, images, strict=True):
                left, bottom, right, top = image.get_bounds()
                assert (box.x, box.width, box.height) == pytest.approx(
                    (left / width, (right - left) / width, (top - bottom) / height), abs=0.001
                )
                # Additional instructions on a shard can shift its code vertically.
                assert box.y == pytest.approx(
                    1 - top / height, abs=0.02 if name in SHARD_KINDS else 0.001
                )
