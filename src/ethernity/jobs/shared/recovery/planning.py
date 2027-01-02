#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

"""Inspect recovery inputs and build strict execution plans from workflow requests."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from ethernity.config import load_app_config
from ethernity.core.paths import expand_user_path
from ethernity.crypto.age_policy import RecoveryResourceLimitError
from ethernity.crypto.document_identity import normalize_doc_hash_hex
from ethernity.encoding.frame_sets import (
    deduplicate_frame_slots,
    split_main_and_auth_frames,
)
from ethernity.encoding.framing import Frame
from ethernity.extensions.recovery import (
    ImportedRecoveryDocument,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import Phase, report
from ethernity.jobs.shared.inspection import BlockingIssue, blocking_issue
from ethernity.jobs.shared.recovery import inputs as recover_inputs, root_selection
from ethernity.jobs.shared.recovery.inspection import inspect_document
from ethernity.jobs.shared.recovery.models import (
    RecoveryInspection,
    RecoveryUnlockStatus,
)
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import (
    LoadedRecoveryInputs,
    LoadedRecoverySource,
    recovery_source_fields,
    require_recovery_frames,
)


@dataclass(frozen=True)
class RecoveryPlan(RecoveryInspection):
    """Resolved recovery inputs, verification state, and output preferences."""

    output_path: str | None = None
    output_is_directory: bool = False
    extension_index: int | None = None
    extension_doc_hash: str | None = None
    expected_head_doc_hash: str | None = None

    @property
    def import_documents(self) -> tuple[ImportedRecoveryDocument, ...]:
        return self.loaded_source.documents

    @property
    def passphrase(self) -> str:
        value = self.unlock.resolved_passphrase
        if value is None or not self.unlock.satisfied or self.blocking_issues:
            raise ValueError("Recovery plan is not ready to unlock the backup.")
        return value


def inspect_from_request(
    inputs: recover_inputs.RecoveryInputs,
    *,
    config_path: Path | None = None,
    paper_size: str | None = None,
    allow_unsigned: bool = False,
    strict: bool = False,
    session: RecoverySession | None = None,
) -> RecoveryInspection:
    """Load and inspect the sources selected by the job."""

    report(Phase.CONFIGURATION)
    load_app_config(config_path, paper_size=paper_size)
    session = session or RecoverySession()
    loaded = session.load(inputs, allow_unsigned=allow_unsigned)
    return inspect_loaded_recovery(
        loaded, inputs, allow_unsigned=allow_unsigned, strict=strict, session=session
    )


def inspect_loaded_recovery(
    loaded: LoadedRecoveryInputs,
    args: recover_inputs.RecoveryInputs,
    *,
    strict: bool,
    allow_unsigned: bool = False,
    session: RecoverySession | None = None,
) -> RecoveryInspection:
    """Select and authenticate decoded input once for inspection or execution."""
    session = session or RecoverySession()
    previous = session.prepared(loaded, args, strict=strict, allow_unsigned=allow_unsigned)
    if previous is not None:
        return previous
    source = loaded.source
    input_label, input_detail = source.input_label, source.input_detail
    frames, shard_frames = recover_inputs.route_document_frames(
        list(source.frames), list(loaded.shard_frames), passphrase=args.passphrase
    )
    extra_auth_frames = list(source.extra_auth_frames)
    require_recovery_frames(frames, input_label)
    import_documents = source.documents
    try:
        selection = root_selection.select_recovery_root(
            import_documents,
            shard_frames=shard_frames,
            passphrase=args.passphrase,
            allow_unsigned=allow_unsigned,
            notice_sink=report,
        )
    except RecoveryResourceLimitError:
        raise
    except Exception as exc:
        if strict:
            raise
        result = _inspect_unselected_import_documents(
            loaded_source=source,
            import_documents=import_documents,
            frames=frames,
            extra_auth_frames=extra_auth_frames,
            shard_frames=shard_frames,
            allow_unsigned=allow_unsigned,
            input_label=input_label,
            input_detail=input_detail,
            unlock=_root_selection_failure(
                passphrase=args.passphrase,
                shard_frames=shard_frames,
                message=str(exc),
                import_documents=import_documents,
            ),
        )
        session.remember_preparation(loaded, args, result)
        return result

    root = (
        selection.decoded_import_session.root_document
        if selection.decoded_import_session is not None
        else source.documents[0]
    )
    inspection = inspect_document(
        source.assembled_root(root.doc_id),
        loaded_source=source,
        shard_frames=list(selection.shard_frames),
        passphrase=selection.passphrase,
        allow_unsigned=allow_unsigned,
        _notice_sink=report,
        strict=strict,
        authenticated=session.authenticated_document(
            source, root.doc_hash, allow_unsigned=allow_unsigned
        ),
    )
    unlock = selection.shard_unlock or inspection.unlock
    if not inspection.unlock.satisfied:
        unlock = replace(unlock, satisfied=False, resolved_passphrase=None)
    result = replace(
        inspection,
        unlock=unlock,
        decoded_import_session=selection.decoded_import_session,
        source=inspection.source.with_shards(shard_frames),
    )
    session.remember_preparation(loaded, args, result)
    return result


def checked_extension_hash(index: int | None, fingerprint: str | None) -> str | None:
    """Reject conflicting or malformed version selectors before reading any pages."""
    if fingerprint is None:
        return None
    if index is not None:
        raise ValueError("use either --extension-index or --extension-doc-hash, not both")
    return normalize_doc_hash_hex(fingerprint, option="--extension-doc-hash")


def checked_expected_head(fingerprint: str | None) -> str | None:
    if fingerprint is None:
        return None
    return normalize_doc_hash_hex(fingerprint, option="expected latest backup fingerprint")


def plan_from_request(
    inputs: recover_inputs.RecoveryInputs,
    *,
    config_path: Path | None = None,
    allow_unsigned: bool = False,
    extension_index: int | None = None,
    extension_doc_hash: str | None = None,
    expected_head_doc_hash: str | None = None,
    output_path: Path | None = None,
    output_is_directory: bool = False,
    session: RecoverySession | None = None,
) -> RecoveryPlan:
    """Authenticate and unlock the sources, then bind the selected version."""
    extension_doc_hash = checked_extension_hash(extension_index, extension_doc_hash)
    expected_head_doc_hash = checked_expected_head(expected_head_doc_hash)
    inspection = inspect_from_request(
        inputs, config_path=config_path, allow_unsigned=allow_unsigned, strict=True, session=session
    )
    return plan_from_inspection(
        inspection,
        allow_unsigned=allow_unsigned,
        extension_index=extension_index,
        extension_doc_hash=extension_doc_hash,
        expected_head_doc_hash=expected_head_doc_hash,
        output_path=output_path,
        output_is_directory=output_is_directory,
    )


def plan_from_inspection(
    inspection: RecoveryInspection,
    *,
    allow_unsigned: bool = False,
    extension_index: int | None = None,
    extension_doc_hash: str | None = None,
    expected_head_doc_hash: str | None = None,
    output_path: Path | None = None,
    output_is_directory: bool = False,
) -> RecoveryPlan:
    """Freeze verified preparation with the requested version and output choices."""
    if inspection.allow_unsigned != allow_unsigned:
        raise ValueError("Recovery authentication policy changed after preparation.")
    if inspection.blocking_issues or not inspection.unlock.satisfied:
        raise ValueError("Recovery inputs have not passed preparation.")
    if inspection.unlock.resolved_passphrase is None:
        raise ValueError("Recovery preparation is missing the passphrase.")
    return RecoveryPlan(
        ciphertext=inspection.ciphertext,
        doc_id=inspection.doc_id,
        doc_hash=inspection.doc_hash,
        auth_payload=inspection.auth_payload,
        auth_status=inspection.auth_status,
        allow_unsigned=inspection.allow_unsigned,
        unlock=inspection.unlock,
        blocking_issues=inspection.blocking_issues,
        output_path=expand_user_path(output_path),
        output_is_directory=output_is_directory,
        extension_index=extension_index,
        extension_doc_hash=extension_doc_hash,
        expected_head_doc_hash=expected_head_doc_hash,
        loaded_source=inspection.loaded_source,
        decoded_import_session=inspection.decoded_import_session,
        source=inspection.source,
    )


def _inspect_unselected_import_documents(
    *,
    loaded_source: LoadedRecoverySource,
    import_documents: tuple[ImportedRecoveryDocument, ...],
    frames: list[Frame],
    extra_auth_frames: list[Frame],
    shard_frames: list[Frame],
    allow_unsigned: bool,
    input_label: str | None,
    input_detail: str | None,
    unlock: RecoveryUnlockStatus,
) -> RecoveryInspection:
    candidate = import_documents[0]
    deduped = deduplicate_frame_slots([*frames, *extra_auth_frames])
    main_frames, auth_frames = split_main_and_auth_frames(deduped)
    auth_status = _ambiguous_import_auth_status(auth_frames, allow_unsigned=allow_unsigned)
    blocking_issues = [
        *_ambiguous_import_auth_blockers(auth_frames, allow_unsigned=allow_unsigned),
        *unlock.blocking_issues,
    ]
    return RecoveryInspection(
        loaded_source=loaded_source,
        ciphertext=candidate.ciphertext,
        doc_id=candidate.doc_id,
        doc_hash=candidate.doc_hash,
        auth_payload=None,
        auth_status=auth_status,
        allow_unsigned=allow_unsigned,
        unlock=unlock,
        blocking_issues=tuple(blocking_issues),
        source=recovery_source_fields(
            input_label,
            input_detail,
            main_frames,
            auth_frames,
            shard_frames,
        ),
    )


def _ambiguous_import_auth_status(auth_frames: list[Frame], *, allow_unsigned: bool) -> str:
    if auth_frames:
        return "ignored"
    if allow_unsigned:
        return "skipped"
    return "missing"


def _ambiguous_import_auth_blockers(
    auth_frames: list[Frame],
    *,
    allow_unsigned: bool,
) -> tuple[BlockingIssue, ...]:
    if auth_frames or allow_unsigned:
        return ()
    return (
        blocking_issue(
            issue_codes.AUTH_PAYLOAD_MISSING,
            "missing AUTH payload; provide AUTH input to check readiness",
        ),
    )


def _root_selection_failure(
    *,
    passphrase: str | None,
    shard_frames: list[Frame],
    message: str,
    import_documents: tuple[ImportedRecoveryDocument, ...],
) -> RecoveryUnlockStatus:
    if passphrase:
        mode = "passphrase"
        code = "UNLOCK_FAILED"
        detail = f"provided passphrase could not select a root backup: {message}"
    elif shard_frames:
        mode = "shards"
        code = issue_codes.PASSPHRASE_SHARDS_INVALID
        detail = f"passphrase shard inputs could not select a root backup: {message}"
    else:
        mode = "missing"
        code = issue_codes.PASSPHRASE_REQUIRED
        detail = "passphrase or passphrase shard inputs are required to select the root backup"
    return RecoveryUnlockStatus.unavailable(
        mode,
        (_import_root_selection_blocker(code, detail, import_documents=import_documents),),
    )


def _import_root_selection_blocker(
    code: str,
    message: str,
    *,
    import_documents: tuple[ImportedRecoveryDocument, ...],
) -> BlockingIssue:
    return blocking_issue(
        code,
        message,
        details={
            "stage": "root_selection",
            "main_document_count": len(import_documents),
            "candidate_doc_ids": [document.doc_id.hex() for document in import_documents],
        },
    )
