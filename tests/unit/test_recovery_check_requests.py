from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.execution.recovery_check_requests import (
    generated_recovery_request,
    older_sheets_of,
)
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.opening.backup_snapshot import LoadedVersion, OpenBackupSnapshot
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult, RecoverySheetCreationResult
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet


def test_generated_update_check_keeps_ancestry_and_pins_new_head(tmp_path: Path) -> None:
    parent_hash = "11" * 32
    new_hash = "22" * 32
    state = AddFilesRequest(
        source_paths=[tmp_path / "original.pdf"],
        payloads_file=tmp_path / "updates.bin",
        recovery_documents=[tmp_path / "root-sheet.pdf"],
        auth_text_file=tmp_path / "signature.txt",
        passphrase="remembered phrase",
        expected_head_doc_hash=parent_hash,
    )
    reviewed = _reviewed(state)
    result = AddFilesExecutionResult(
        PublishedExtensionResult(
            index=1,
            doc_id=b"D" * 8,
            doc_hash=bytes.fromhex(new_hash),
            final_dir=tmp_path,
            qr_document_path=tmp_path / "update.pdf",
            recovery_document_path=tmp_path / "recovery-guide.pdf",
        ),
        RecoverySheetCreationResult(status="created", paths=(tmp_path / "sheet.pdf",)),
    )
    request = generated_recovery_request(reviewed, result)
    assert request.documents == (tmp_path / "update.pdf", tmp_path / "sheet.pdf")
    assert request.expected_head_doc_hash == new_hash
    assert request.base_request is not None
    assert request.base_request.scan_paths == (tmp_path / "original.pdf",)
    assert request.base_request.payloads_file == state.payloads_file
    assert request.base_request.auth_text_file == state.auth_text_file
    assert request.base_request.shard_scan_paths == tuple(state.recovery_documents)
    assert request.base_request.expected_head_doc_hash is None


def test_generated_check_requires_explicit_carriers_without_filename_fallback(
    tmp_path: Path,
) -> None:
    result = BackupResult(
        doc_id=b"D" * 8,
        qr_path=tmp_path / "something.pdf",
        recovery_path=tmp_path / "qr_document.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
        kit_index_path=tmp_path / "recovery-sheet.pdf",
    )
    request = generated_recovery_request(ReviewedTask.capture(BackupRequest()), result)
    assert request.documents == (result.qr_path,)
    assert request.expected_head_doc_hash is None


def test_the_check_of_a_new_or_rebuilt_backup_pins_the_head_of_the_result(
    tmp_path: Path,
) -> None:
    new_hash = "42" * 32
    carrier = tmp_path / "arbitrary-created-document.pdf"
    result = BackupResult(
        doc_id=b"D" * 8,
        qr_path=carrier,
        recovery_path=tmp_path / "guide.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
        doc_hash=bytes.fromhex(new_hash),
    )
    for state in (BackupRequest(), RebuildRequest(expected_head_doc_hash="13" * 32)):
        generated = generated_recovery_request(ReviewedTask.capture(state), result)
        assert generated.expected_head_doc_hash == new_hash, type(state).__name__


_ORIGINAL, _UPDATE = "11" * 32, "22" * 32


def _sheet(number: int, file: Path | None = None, of: str = _ORIGINAL) -> CheckedSheet:
    return CheckedSheet(
        file=file,
        kind="passphrase",
        number=number,
        needed=2,
        total=3,
        fits=True,
        words=f"Shard {number} of 3",
        belongs_to=of,
    )


def _opened(*sheets: CheckedSheet) -> OpenBackupSnapshot:
    versions = (
        LoadedVersion(index=0, name="Original", state="usable", fingerprint=_ORIGINAL),
        LoadedVersion(index=1, name="01", state="usable", fingerprint=_UPDATE, is_newest=True),
    )
    return OpenBackupSnapshot(phase="open", form="files", versions=versions, sheets=sheets)


def test_an_update_is_checked_with_the_sheets_of_the_original_that_opened_it() -> None:
    scans = [Path("three.pdf"), Path("one.pdf")]
    state = AddFilesRequest(recovery_documents=scans)
    sheets = older_sheets_of(state, _opened(_sheet(3, scans[0]), _sheet(1, scans[1])))
    assert sheets is not None
    assert (sheets.loaded, sheets.needed, sheets.total) == ((1, 3), 2, 3)
    among_the_pages = older_sheets_of(AddFilesRequest(), _opened(_sheet(2), _sheet(3)))
    assert among_the_pages is not None and among_the_pages.loaded == (2, 3)


@pytest.mark.parametrize(
    "sheet",
    [None, _sheet(1, Path("waits.pdf")), _sheet(1, of=_UPDATE)],
    ids=["no sheet", "one that waits beside the passphrase", "one that an update made"],
)
def test_an_update_is_checked_with_the_passphrase_when_no_sheet_opened_it(
    sheet: CheckedSheet | None,
) -> None:
    state = AddFilesRequest(passphrase="plum orbit")
    assert older_sheets_of(state, _opened(*(() if sheet is None else (sheet,)))) is None


def _reviewed(state: AddFilesRequest) -> ReviewedTask:
    # Only the task snapshot is consumed by the request mapper.
    return ReviewedTask.capture(state)
