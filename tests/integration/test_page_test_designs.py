"""Check the desk's page counts and sketches against the PDFs saved by every design."""

from __future__ import annotations

import random
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PageObject, PdfReader, PdfWriter

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.printing.page_plan import count_backup
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import PageTest, check_page
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.defaults import request_from_saved_defaults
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
    records = tmp_path / "records.bin"
    records.write_bytes(random.Random(4471).randbytes(6000 if design == "maritime" else 9000))
    backup = request_from_saved_defaults(BackupRequest, {}, {}, None)
    backup.design = design
    backup.input_paths = [records]
    backup.output_dir = tmp_path / "backup"
    edits = BackupEdits()
    assert edits.set_sheet_count(backup, 2) is None
    assert edits.set_signing_key(backup, "sharded") is None
    if design == "sentinel":
        assert edits.set_signing_sheet_count(backup, 3) is None
    if design == "maritime":
        backup.qr_chunk_size = 256
    return backup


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
    for document in saved:
        assert document.path.name.startswith(prefixes[document.kind])
    (pdf,) = (document.path for document in saved if document.kind == "backup")
    sheet, *_ = (document.path for document in saved if document.kind == "sheet")
    # The app knows the fingerprint after a backup too, so the PDFs need no reading again.
    assert result.doc_hash is not None
    fingerprint = result.doc_hash.hex()
    request = GeneratedRecoveryCheckRequest((pdf, sheet), expected_head_doc_hash=fingerprint)

    pages = PdfReader(pdf).pages
    (planned_backup,) = (doc for doc in count.plan.documents if doc.kind == "backup")
    assert planned_backup.codes == sum(len(page.images) for page in pages)
    assert len(pages) > 1
    for number in (0, len(pages) - 1):
        scan = _scan(pages[number], tmp_path / f"page-{number + 1}.pdf")
        answer = check_page(scan, request)
        # The picture beside the words has a place for each of these codes.
        (paper,) = answer.papers
        printed = PrintedDocument("backup", made_by="backup", codes=paper.codes_in_all)
        drawn = page_sketch(design, backup.paper_size or "A4", printed, number + 1, len(pages))
        assert len(drawn.codes) == paper.codes == len(pages[number].images)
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

    # Once the codes are read, recognizing a signature or a shard is design independent.
    # Use Sentinel's different first and continuation grids for the incomplete scan.
    if design != "sentinel":
        return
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
                f"1 of {len(pages[-1].images)} codes read",
            )
        ],
    )

    scan = _scan(PdfReader(sheet).pages[0], tmp_path / "sheet.pdf")
    passed, title, [(name, codes)] = _said(check_page(scan, request))
    assert (passed, title, codes) == (True, "This shard is good", "Its code reads")
    assert name.startswith("Shard ")
