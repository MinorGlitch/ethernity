"""The page test counts the codes on the pages of the saved PDF, so every design has to pass it."""

from __future__ import annotations

import random
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.printing.page_plan import count_backup
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.printing.page_test import PageTest, check_page
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.defaults import request_from_saved_defaults
from tests.support.samples import DESIGNS


def _page(source: Path, number: int, scan: Path) -> Path:
    writer = PdfWriter()
    writer.add_page(PdfReader(source).pages[number])
    writer.write(scan)
    return scan


def _said(answer: PageTest) -> tuple[bool, str, list[tuple[str, str]]]:
    return answer.passed, answer.title, [(line.text, line.detail) for line in answer.pages]


@pytest.mark.parametrize("design", DESIGNS)
def test_the_pages_and_the_sheets_of_every_design_can_be_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, design: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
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

    pages = [page.images for page in PdfReader(pdf).pages]
    (planned_backup,) = (doc for doc in count.plan.documents if doc.kind == "backup")
    assert planned_backup.codes == sum(len(images) for images in pages)
    assert len(pages) > 1
    for number in (0, len(pages) - 1):
        answer = check_page(_page(pdf, number, tmp_path / "page.pdf"), request)
        # The picture beside the words has a place for each of these codes.
        (paper,) = answer.papers
        printed = PrintedDocument("backup", made_by="backup", codes=paper.codes_in_all)
        drawn = page_sketch(design, backup.paper_size or "A4", printed, number + 1, len(pages))
        assert len(drawn.codes) == paper.codes == len(pages[number])
        assert _said(answer) == (
            True,
            "This page is good",
            [
                (
                    f"Backup, page {number + 1} of {len(pages)}",
                    f"All {len(pages[number])} codes read",
                )
            ],
        )

    signature = Image.open(BytesIO(pages[-1][-1].data)).convert("RGB")
    photo = tmp_path / "photo.png"
    signature.save(photo)
    assert _said(check_page(photo, request)) == (
        False,
        "This page is not good yet",
        [(f"Backup, page {len(pages)} of {len(pages)}", f"1 of {len(pages[-1])} codes read")],
    )

    passed, title, [(name, codes)] = _said(
        check_page(_page(sheet, 0, photo.with_suffix(".pdf")), request)
    )
    assert (passed, title, codes) == (True, "This shard is good", "Its code reads")
    assert name.startswith("Shard ")
