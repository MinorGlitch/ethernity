from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest

from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_snapshot import LoadedVersion, OpenBackupSnapshot
from ethernity.tasks.models import TaskExecutionResult, TaskResultDetail
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.recovery_check_requests import generated_recovery_request, older_sheets_of
from ethernity.tasks.recovery_inputs import CheckedSheet
from ethernity.tasks.reviewed import ReviewedTask


def test_generated_update_check_keeps_ancestry_and_pins_new_head(tmp_path: Path) -> None:
    parent_hash = "11" * 32
    new_hash = "22" * 32
    state = AddFilesTaskState(
        source_paths=[tmp_path / "original.pdf"],
        payloads_file=tmp_path / "updates.bin",
        recovery_documents=[tmp_path / "root-sheet.pdf"],
        auth_text_file=tmp_path / "signature.txt",
        passphrase="remembered phrase",
        expected_head_doc_hash=parent_hash,
    )
    reviewed = _reviewed(state)
    result = TaskExecutionResult(
        status="succeeded",
        message="Update created.",
        output_paths=(
            tmp_path / "update.pdf",
            tmp_path / "recovery-guide.pdf",
            tmp_path / "sheet.pdf",
            tmp_path / "index.html",
        ),
        recovery_check_paths=(tmp_path / "update.pdf", tmp_path / "sheet.pdf"),
        details=(TaskResultDetail(key="doc_hash", label="Fingerprint", value=new_hash),),
    )
    request = generated_recovery_request(reviewed, result)
    assert request.documents == result.recovery_check_paths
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
    reviewed = _reviewed(AddFilesTaskState())
    result = TaskExecutionResult(
        status="succeeded",
        message="Created.",
        output_paths=(tmp_path / "qr_document.pdf", tmp_path / "recovery-sheet.pdf"),
    )
    assert generated_recovery_request(reviewed, result).documents == ()


def test_generated_check_preserves_typed_carriers_without_guessing_filenames(
    tmp_path: Path,
) -> None:
    carriers = (tmp_path / "first-page.pdf", tmp_path / "second-page.pdf")
    result = TaskExecutionResult(
        status="succeeded",
        message="Created.",
        output_paths=(*carriers, tmp_path / "qr_document.pdf"),
        recovery_check_paths=carriers,
    )
    assert generated_recovery_request(_reviewed(AddFilesTaskState()), result).documents == carriers


@pytest.mark.parametrize("task", ("backup", "rebuild"))
def test_root_document_checks_pin_new_result_identity(
    task: Literal["backup", "rebuild"], tmp_path: Path
) -> None:
    new_hash = "42" * 32
    state: BackupTaskState | RebuildTaskState = (
        BackupTaskState()
        if task == "backup"
        else RebuildTaskState(expected_head_doc_hash="13" * 32)
    )
    reviewed = ReviewedTask.capture(state)
    carrier = tmp_path / "arbitrary-created-document.pdf"
    result = TaskExecutionResult(
        status="succeeded",
        message="Created.",
        output_paths=(carrier,),
        recovery_check_paths=(carrier,),
        details=(TaskResultDetail(key="doc_hash", label="Full fingerprint", value=new_hash),),
    )
    generated = generated_recovery_request(reviewed, result)
    assert generated.expected_head_doc_hash == new_hash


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
    state = AddFilesTaskState(recovery_documents=scans)
    sheets = older_sheets_of(state, _opened(_sheet(3, scans[0]), _sheet(1, scans[1])))
    assert sheets is not None
    assert (sheets.loaded, sheets.needed, sheets.total) == ((1, 3), 2, 3)
    among_the_pages = older_sheets_of(AddFilesTaskState(), _opened(_sheet(2), _sheet(3)))
    assert among_the_pages is not None and among_the_pages.loaded == (2, 3)


@pytest.mark.parametrize(
    "sheet",
    [None, _sheet(1, Path("waits.pdf")), _sheet(1, of=_UPDATE)],
    ids=["no sheet", "one that waits beside the passphrase", "one that an update made"],
)
def test_an_update_is_checked_with_the_passphrase_when_no_sheet_opened_it(
    sheet: CheckedSheet | None,
) -> None:
    state = AddFilesTaskState(passphrase="plum orbit")
    assert older_sheets_of(state, _opened(*(() if sheet is None else (sheet,)))) is None


def _reviewed(state: AddFilesTaskState) -> ReviewedTask:
    # Only the task snapshot is consumed by the request mapper.
    return ReviewedTask.capture(state)
