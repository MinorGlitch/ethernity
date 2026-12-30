"""Map completed task output to read-only recovery checks."""

from __future__ import annotations

from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.recovery.recovery_inputs import SheetCount, count_sheets
from ethernity.jobs.shared.requests import RecoveryRequest


def generated_recovery_request(
    reviewed: ReviewedTask,
    result: BackupResult | AddFilesExecutionResult,
) -> GeneratedRecoveryCheckRequest:
    state = reviewed.state_snapshot
    ancestry = None
    if isinstance(state, AddFilesRequest):
        ancestry = RecoveryRequest(
            frames=state.parsed_recovery_text().require_frames(),
            recovery_text_file=state.recovery_text_file if not state.recovery_text else None,
            payloads_file=state.payloads_file,
            scan_paths=tuple(state.source_paths),
            shard_scan_paths=tuple(state.recovery_documents),
            shard_payload_files=tuple(state.recovery_payload_files),
            auth_text_file=state.auth_text_file,
            auth_payloads_file=state.auth_payloads_file,
        )
    return GeneratedRecoveryCheckRequest(
        documents=result.recovery_check_paths,
        passphrase=getattr(state, "passphrase", None),
        config_path=state.config_path,
        expected_head_doc_hash=_result_head(result),
        base_request=ancestry,
    )


def older_sheets_of(state: AddFilesRequest, snapshot: OpenBackupSnapshot) -> SheetCount | None:
    """The sheets that the check of an update opens the backup with, next to those it made.

    They are the sheets of the original that the request above has too: among the pages, and in
    the files that unlock it. None when the check takes the passphrase.
    """

    if not snapshot.versions:
        return None
    files = {*state.recovery_documents, *state.recovery_payload_files}
    sheets = tuple(sheet for sheet in snapshot.sheets if sheet.file is None or sheet.file in files)
    original = snapshot.versions[0].fingerprint
    return count_sheets(sheets, "passphrase", belonging_to=original) if original else None


def _result_head(
    result: BackupResult | AddFilesExecutionResult,
) -> str | None:
    if isinstance(result, AddFilesExecutionResult):
        return result.doc_hash
    return result.doc_hash.hex() if result.doc_hash else None
