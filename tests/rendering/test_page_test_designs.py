"""Check the desk's page counts and sketches against the PDFs saved by every design."""

from __future__ import annotations

import random
from io import BytesIO
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image
from pypdf import PageObject, PdfReader, PdfWriter

from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.printing.page_plan import count_backup
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import PageTest, check_page
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from tests.support.samples import DESIGNS


def _scan(page: PageObject, path: Path) -> Path:
    """Reprint one page. The desk rejects both the original and a byte-for-byte copy."""
    writer = PdfWriter()
    writer.add_page(page)
    writer.write(path)
    return path


def _said(answer: PageTest) -> tuple[bool, str, list[tuple[str, str]]]:
    return answer.passed, answer.title, [(line.text, line.detail) for line in answer.pages]


@pytest.fixture
def backup(tmp_path: Path, design: str) -> BackupRequest:
    # Keep several pages of codes with a small recovery guide. Sentinel's extra
    # sheets make the inventory continue twice.
    records = tmp_path / "records.bin"
    records.write_bytes(random.Random(4471).randbytes(6000 if design == "maritime" else 1800))
    sheets = 2 if design == "sentinel" else 1
    return BackupRequest(
        design=design,
        input_paths=[records],
        output_dir=tmp_path / "backup",
        qr_chunk_size=256 if design == "maritime" else 128,
        recovery_method="custom_shards",
        shard_count=sheets,
        shard_threshold=sheets,
        signing_key_mode="sharded",
        signing_key_shard_threshold=sheets,
        signing_key_shard_count=3 if design == "sentinel" else sheets,
    )


@pytest.mark.usefixtures("quick_encryption")
@pytest.mark.parametrize("design", DESIGNS)
def test_the_planned_pages_of_every_design_match_the_printed_backup(
    tmp_path: Path, design: str, backup: BackupRequest
) -> None:
    count = count_backup(backup)
    assert count.problem is None
    assert count.plan is not None
    planned = [(doc.kind, doc.pages) for doc in count.plan.documents]
    if design == "sentinel":
        assert planned.count(("inventory", 3)) == 1
    if design == "maritime":
        assert planned.count(("backup", 3)) == 1

    result = create_backup(backup)
    saved = result.documents
    assert count.plan.pdfs == len(result.output_paths)
    assert [(doc.kind, doc.pages) for doc in saved] == planned
    prefixes = {
        "backup": "qr_document",
        "guide": "recovery_document",
        "inventory": "recovery_kit_index",
        "sheet": "shard",
        "signing_sheet": "signing-key-shard",
    }
    # The job uses pypdf. Independently count the pages and painted codes in PDFium.
    codes = []
    for document in saved:
        assert document.path.name.startswith(prefixes[document.kind])
        with pdfium.PdfDocument(document.path) as pdf:
            assert len(pdf) == document.pages
            if document.kind == "backup":
                for page in pdf:
                    images = page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                    codes.append(len(list(images)))

    (main,) = (doc for doc in count.plan.documents if doc.kind == "backup")
    assert len(codes) > 1
    assert main.codes == sum(codes)
    printed = PrintedDocument("backup", codes=main.codes)
    for number, expected in enumerate(codes, 1):
        drawn = page_sketch(design, backup.paper_size, printed, number, len(codes))
        assert len(drawn.codes) == expected

    # The scanner identifies pages by the codes alone. Exercise both kinds of
    # grid on Sentinel, whose first page holds fewer codes than a continuation.
    if design == "sentinel":
        assert result.doc_hash is not None
        _check_scans(tmp_path, result.qr_path, result.shard_paths[0], result.doc_hash, codes)


def _check_scans(
    tmp_path: Path, pdf_path: Path, sheet: Path, doc_hash: bytes, codes: list[int]
) -> None:
    request = GeneratedRecoveryCheckRequest(
        (pdf_path, sheet), expected_head_doc_hash=doc_hash.hex()
    )
    pages = PdfReader(pdf_path).pages
    for number in (0, len(pages) - 1):
        scan = _scan(pages[number], tmp_path / f"page-{number + 1}.pdf")
        answer = check_page(scan, request)
        (paper,) = answer.papers
        assert paper.codes == codes[number]
        assert paper.codes_in_all == sum(codes)
        assert _said(answer) == (
            True,
            "This page is good",
            [
                (
                    f"Backup, page {number + 1} of {len(pages)}",
                    f"All {paper.codes} codes read",
                )
            ],
        )

    data = pages[-1].images[-1].data
    assert data is not None
    signature = Image.open(BytesIO(data)).convert("RGB")
    photo = tmp_path / "photo.png"
    signature.save(photo)
    assert _said(check_page(photo, request)) == (
        False,
        "This page is not good yet",
        [
            (
                f"Backup, page {len(pages)} of {len(pages)}",
                f"1 of {codes[-1]} codes read",
            )
        ],
    )

    scan = _scan(PdfReader(sheet).pages[0], tmp_path / "sheet.pdf")
    passed, title, [(name, detail)] = _said(check_page(scan, request))
    assert (passed, title, detail) == (True, "This shard is good", "Its code reads")
    assert name.startswith("Shard ")
