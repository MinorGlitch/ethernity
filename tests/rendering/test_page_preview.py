"""Compare desk preview geometry with the finished PDF, independent of the layout engine."""

from dataclasses import replace

import pypdfium2 as pdfium
import pytest
from pypdf import PdfReader

from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.types import DocumentOrigin, ShardPosition
from tests.support.documents import document, with_codes
from tests.support.samples import SHARD_KINDS

SHEET = ShardPosition(index=1, total=3, threshold=2)
# Each document as tests.support.documents prints it, and the name it has in the design files.
DOCUMENTS: dict[str, PrintedDocument] = {
    "main": PrintedDocument("backup"),
    "recovery": PrintedDocument("guide"),
    "kit_index": PrintedDocument("inventory"),
    "shard": PrintedDocument("sheet", sheet=SHEET),
    "signing_key_shard": PrintedDocument("signing_sheet", sheet=SHEET),
    "kit": PrintedDocument("kit"),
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
def test_preview_matches_printed_pages(tmp_path, design, name, paper):
    inputs = document(tmp_path, design, name, paper=PAPER_SIZES[paper])
    if name == "kit":
        inputs = replace(inputs, origin=DocumentOrigin(kind="recovery_kit"))
    shown = DOCUMENTS[name]
    if name in ("main", "kit"):
        count = sum(len(page_sketch(design, paper, shown, i).codes) for i in (1, 2))
        inputs = with_codes(inputs, count)
        shown = PrintedDocument(shown.kind, codes=count)
    render_frames_to_pdf(inputs)
    pages = PdfReader(inputs.output_path).pages
    with pdfium.PdfDocument(inputs.output_path) as pdf:
        for index, printed in enumerate(pages[:2]):
            preview = page_sketch(design, paper, shown, index + 1, len(pdf))
            page = pdf[index]
            width, height = page.get_size()
            assert (preview.width_mm, preview.height_mm) == pytest.approx(
                (width * 25.4 / 72, height * 25.4 / 72), abs=0.1
            )
            assert preview.title in printed.extract_text()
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
