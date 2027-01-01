"""Map completed task output to read-only recovery checks."""

from __future__ import annotations

from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.app.desk.opening.sheets import SheetCount, count_sheets
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs


def generated_recovery_request(
    reviewed: ReviewedTask,
    result: BackupResult | AddFilesExecutionResult,
) -> GeneratedRecoveryCheckRequest:
    state = reviewed.state_snapshot
    ancestry = state.inputs if isinstance(state, AddFilesRequest) else RecoveryInputs()
    passphrase = None
    if isinstance(state, BackupRequest):
        passphrase = state.passphrase
    elif isinstance(state, RebuildRequest):
        passphrase = state.inputs.passphrase
    return GeneratedRecoveryCheckRequest(
        documents=result.recovery_check_paths,
        passphrase=passphrase,
        config_path=state.config_path,
        expected_head_doc_hash=_result_head(result),
        base_inputs=ancestry,
    )


def older_sheets_of(state: AddFilesRequest, snapshot: OpenBackupSnapshot) -> SheetCount | None:
    """The sheets that the check of an update opens the backup with, next to those it made.

    They are the sheets of the original that the request above has too: among the pages, and in
    the files that unlock it. None when the check takes the passphrase.
    """

    if not snapshot.versions:
        return None
    files = {*state.inputs.recovery_documents, *state.inputs.recovery_payload_files}
    sheets = tuple(sheet for sheet in snapshot.sheets if sheet.file is None or sheet.file in files)
    original = snapshot.versions[0].fingerprint
    return count_sheets(sheets, "passphrase", belonging_to=original) if original else None


def _result_head(
    result: BackupResult | AddFilesExecutionResult,
) -> str | None:
    if isinstance(result, AddFilesExecutionResult):
        return result.doc_hash
    return result.doc_hash.hex() if result.doc_hash else None
