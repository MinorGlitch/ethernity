"""The page test counts the codes on the pages of the saved PDF, so every design has to pass it."""

from __future__ import annotations

import random
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from ethernity.render.designs import list_design_definitions
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.page_test import PageTest, check_page
from ethernity.tasks.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.tasks.saved_defaults import state_from_saved_defaults
from ethernity.tasks.settings import SettingsTaskState


def _page(source: Path, number: int, scan: Path) -> Path:
    writer = PdfWriter()
    writer.add_page(PdfReader(source).pages[number])
    writer.write(scan)
    return scan


def _said(answer: PageTest) -> tuple[bool, str, list[tuple[str, str]]]:
    return answer.passed, answer.title, [(line.text, line.detail) for line in answer.pages]


@pytest.mark.parametrize("design", sorted(list_design_definitions()))
def test_the_pages_and_the_sheets_of_every_design_can_be_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, design: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    records = tmp_path / "records.bin"
    records.write_bytes(random.Random(4471).randbytes(9000))
    backup = state_from_saved_defaults(BackupTaskState, {}, SettingsTaskState())
    backup.design = design
    backup.input_paths = [records]
    backup.output_dir = tmp_path / "backup"
    result = backup.execute()
    saved = result.documents
    (pdf,) = (document.path for document in saved if document.kind == "backup")
    sheet, *_ = (document.path for document in saved if document.kind == "sheet")
    # The app knows the fingerprint after a backup too, so the PDFs need no reading again.
    (fingerprint,) = (detail.value for detail in result.details if detail.key == "doc_hash")
    assert isinstance(fingerprint, str)
    request = GeneratedRecoveryCheckRequest((pdf, sheet), expected_head_doc_hash=fingerprint)

    pages = [page.images for page in PdfReader(pdf).pages]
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
