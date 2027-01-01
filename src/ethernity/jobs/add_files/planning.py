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

"""Plan updates from authenticated document contents, independent of storage layout."""

from __future__ import annotations

from dataclasses import dataclass, field

from ethernity.config import load_app_config
from ethernity.core.validation import validate_manifest_file_tree
from ethernity.crypto.age_policy import recovery_kdf_budget
from ethernity.crypto.document_identity import normalize_doc_hash_hex
from ethernity.extensions.chain import ValidatedChainState, replay_authenticated_chain
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.formats.extension_mode import UpdateMode, resolve_update_mode
from ethernity.jobs.add_files import scope
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import CommandError
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from ethernity.jobs.shared.recovery.models import RecoveryInspection
from ethernity.jobs.shared.recovery.planning import inspect_from_request, plan_from_inspection


@dataclass(frozen=True)
class UpdateSource:
    """Authenticated backup and resource usage, independent of the selected new files."""

    chain: ValidatedChainState
    update_mode: UpdateMode
    document_count: int
    ciphertext_bytes: int
    trust: RecoveryTrust
    signing_seed: bytes = field(repr=False)
    passphrase: str = field(repr=False)


def open_update_source(request: AddFilesRequest) -> UpdateSource:
    """Authenticate the supplied version even when reusing an estimate of the new files."""

    if not request.inputs.has_source:
        raise AddFilesError(
            code=issue_codes.INPUT_REQUIRED,
            message="Provide backup PDFs, images, recovery text, or QR payloads for Add Files.",
        )
    with recovery_kdf_budget():
        return _open_source(request)


def _open_source(request: AddFilesRequest) -> UpdateSource:
    session = request.recovery_session
    try:
        root = inspect_from_request(
            request.inputs,
            config_path=request.config_path,
            paper_size=request.paper_size,
            session=session,
        )
    except FileNotFoundError as exc:
        raise AddFilesError(
            code=issue_codes.NOT_FOUND, message=str(exc), details={"path": exc.filename}
        ) from exc
    except CommandError as exc:
        raise AddFilesError(code=exc.code, message=exc.message, details=dict(exc.details)) from exc
    except ValueError as exc:
        raise AddFilesError(code=issue_codes.INVALID_INPUT, message=str(exc)) from exc

    if root.blocking_issues:
        issue = root.blocking_issues[0]
        raise AddFilesError(code=issue.code, message=issue.message, details=dict(issue.details))
    try:
        expected = request.expected_head_doc_hash
        if expected is not None:
            expected = normalize_doc_hash_hex(expected, option="--expected-head")
        plan = plan_from_inspection(root, expected_head_doc_hash=expected)
        recovered = session.recover_chain(plan, debug=False)
        if recovered.manifest.sealed:
            raise AddFilesError(
                code=issue_codes.SEALED_ROOT_CANNOT_ACCEPT_UPDATES,
                message="Sealed roots cannot accept updates.",
            )
        chain, signing_seed = _append_chain_state(root, recovered, request)
        update_mode = resolve_update_mode(chain.update_mode, request.update_mode)
    except ExtensionRecoveryError as exc:
        raise AddFilesError(code=exc.code, message=str(exc), details=dict(exc.details)) from exc
    except ValueError as exc:
        raise AddFilesError(code=issue_codes.CHAIN_INVALID, message=str(exc)) from exc

    _require_freshness(expected, chain.head_doc_hash.hex(), request.allow_stale_head)
    assert root.auth_payload is not None
    documents = root.loaded_source.documents
    return UpdateSource(
        chain=chain,
        update_mode=update_mode,
        document_count=len(documents),
        ciphertext_bytes=sum(len(document.ciphertext) for document in documents),
        trust=RecoveryTrust(root.doc_id, root.doc_hash, root.auth_payload.sign_pub),
        signing_seed=signing_seed,
        passphrase=plan.passphrase,
    )


def _append_chain_state(
    root: RecoveryInspection, recovered: ChainRecoveryResult, request: AddFilesRequest
) -> tuple[ValidatedChainState, bytes]:
    signing_seed = recovered.manifest.signing_seed
    if signing_seed is None or root.auth_payload is None:
        raise ValueError("Authenticated root signing key is missing.")
    chain = recovered.validated_chain
    if chain is None:
        if recovered.root_payload is None:
            raise ValueError("Decoded root payload is missing.")
        chunking = load_app_config(
            request.config_path, paper_size=request.paper_size
        ).extension_chunking
        chain = replay_authenticated_chain(
            recovered.manifest,
            recovered.root_payload,
            root_doc_hash=root.doc_hash,
            root_auth_payload=root.auth_payload,
            expected_sign_pub=root.auth_payload.sign_pub,
            extensions=(),
            root_chunking=chunking,
        )
    return chain, signing_seed


def _require_freshness(expected: str | None, head_hash: str, allow_stale_head: bool) -> None:
    if expected is not None:
        if head_hash != expected:
            raise AddFilesError(
                code=issue_codes.RECOVERY_HEAD_UNTRUSTED,
                message="The supplied head does not match the expected head fingerprint.",
                details={"expected_head_doc_hash": expected, "validated_head_doc_hash": head_hash},
            )
    elif not allow_stale_head:
        raise AddFilesError(
            code=issue_codes.RECOVERY_HEAD_UNTRUSTED,
            message=(
                "Provide --expected-head or acknowledge that this is only the "
                "latest supplied version with --allow-stale-head."
            ),
            details={"freshness_scope": "supplied_carriers_only"},
        )


def check_changes(
    chain: ValidatedChainState, selected: scope.SelectedInputScope
) -> scope.InputScopeDiff:
    """An update cannot discard or rename files in the authenticated backup."""

    diff = scope.summarize_scope_diff(chain.files, selected)
    if diff.ambiguous_path_aliases:
        raise AddFilesError(
            code=issue_codes.INVALID_INPUT,
            message="Selected paths resemble existing paths; provide --base-dir to disambiguate.",
            details={
                "path_aliases": [
                    {"selected_path": chosen, "existing_path": existing}
                    for chosen, existing in diff.ambiguous_path_aliases
                ]
            },
        )
    if diff.missing_paths:
        raise AddFilesError(
            code=issue_codes.DELETE_NOT_SUPPORTED,
            message="Add Files cannot delete or rename paths. Create a new backup instead.",
            details={"missing_paths": list(diff.missing_paths)},
        )
    paths = (
        *(item.path for item in chain.files),
        *(item.relative_path for item in selected.input_files),
    )
    try:
        validate_manifest_file_tree(paths, label="Updated file paths")
    except ValueError as exc:
        raise AddFilesError(
            code=issue_codes.DELETE_NOT_SUPPORTED,
            message=(
                f"{exc}. Updates cannot remove conflicting paths. "
                "Create a new backup for this file layout."
            ),
            details={"stage": "file_tree"},
        ) from exc
    if not diff.changed_paths and not diff.new_paths:
        raise AddFilesError(
            code=issue_codes.ADD_FILES_NO_CHANGES,
            message="selected files match the current backup; there is nothing to update",
        )
    return diff
