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

"""Rebuild the latest state of root-plus-extension chains."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto import sharding as sharding_module
from ethernity.crypto.document_identity import doc_id_from_doc_hash
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import Frame, FrameType
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.backup import backup_config, run_backup
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.events import CommandError as ApiCommandError, Phase, report
from ethernity.jobs.shared.file_inputs import InputFile
from ethernity.jobs.shared.issues import TaskValidationError
from ethernity.jobs.shared.recovery.keys import (
    DecodedShard,
    InsufficientShardError,
    RecoveryTrust,
    validate_decoded_shards,
)
from ethernity.jobs.shared.recovery.planning import plan_from_request as plan_recovery_request
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.requests import RecoveryRequest
from ethernity.render.types import DocumentOrigin


def _validated_rebuild_root_dir(root_dir_value: Path) -> Path:
    root_dir = root_dir_value.expanduser()
    if root_dir.is_symlink():
        raise ValueError(f"backup source folder must not be a symlink: {root_dir_value}")
    if not root_dir.exists():
        raise ValueError(f"backup source folder not found: {root_dir_value}")
    if not root_dir.is_dir():
        raise ValueError(f"backup source must be a directory: {root_dir_value}")
    return root_dir


def _reject_rebuild_paths_inside_root(root_dir: Path, request: RebuildRequest) -> None:
    root = root_dir.resolve()
    for name, path in (("output", request.output_dir), ("layout debug", request.layout_debug_dir)):
        if path is not None and path.expanduser().resolve().is_relative_to(root):
            raise ValueError(
                f"rebuild {name} directory must not be the source folder or inside it: {path}"
            )


def _translate_rebuild_head_untrusted(
    exc: ApiCommandError | ExtensionRecoveryError,
) -> ApiCommandError:
    head_label = "requested" if exc.details.get("explicit_selection") else "latest supplied"
    message = f"{head_label} rebuild head could not be trusted; no rebuilt backup was created"
    failure_message = exc.details.get("failure_message")
    if isinstance(failure_message, str) and failure_message:
        message = f"{message}: {failure_message}"
    details = dict(exc.details)
    details["backup_created"] = False
    return ApiCommandError(code=exc.code, message=message, details=details)


def _recover_rebuild_chain(recover_plan, *, session: RecoverySession):
    try:
        return session.recover_chain(recover_plan, debug=False)
    except (ApiCommandError, ExtensionRecoveryError) as exc:
        if exc.code != issue_codes.RECOVERY_HEAD_UNTRUSTED:
            raise
        raise _translate_rebuild_head_untrusted(exc) from exc


def _infer_recovery_sheet_settings(
    *,
    source_key_frames: Sequence[Frame] = (),
    root_doc_id: bytes,
    root_doc_hash: bytes,
    sign_pub: bytes | None,
    passphrase_shard_frames: Sequence[Frame] = (),
    selected_extension_doc_hash: str | None = None,
    validated_shards: Sequence[DecodedShard] = (),
) -> tuple[ShardingConfig | None, ShardingConfig | None]:
    frames = dict.fromkeys((*source_key_frames, *passphrase_shard_frames))
    retained = {item.frame: item for item in validated_shards}
    sheets: list[DecodedShard] = []
    for frame in frames:
        if frame.frame_type != FrameType.KEY_DOCUMENT:
            continue
        try:
            sheets.append(retained[frame] if frame in retained else DecodedShard.decode(frame))
        except ValueError as exc:
            if sign_pub is not None and frame.doc_id == root_doc_id:
                raise ApiCommandError(
                    code=issue_codes.REBUILD_INVALID_POLICY,
                    message=f"invalid root shard payload: {exc}",
                    details={"stage": "root_shard_policy"},
                ) from exc

    root_sheets = [
        item
        for item in sheets
        if item.frame.doc_id == root_doc_id and item.payload.doc_hash == root_doc_hash
    ]
    root_trust = RecoveryTrust(root_doc_id, root_doc_hash, sign_pub)
    passphrase_policy = _sheet_policy(
        root_sheets,
        key_type=sharding_module.KEY_TYPE_PASSPHRASE,
        secret_label="passphrase",
        trust=root_trust,
        require_quorum=True,
        stage="root_shard_policy",
        validated=validated_shards,
    )
    signing_policy = _sheet_policy(
        root_sheets,
        key_type=sharding_module.KEY_TYPE_SIGNING_SEED,
        secret_label="signing key",
        trust=root_trust,
        require_quorum=True,
        stage="root_shard_policy",
        validated=validated_shards,
    )
    if selected_extension_doc_hash:
        selected_hash = bytes.fromhex(selected_extension_doc_hash)
        selected_id = doc_id_from_doc_hash(selected_hash)
        selected_sheets = [
            item
            for item in sheets
            if item.payload.doc_hash == selected_hash
            and item.payload.key_type == sharding_module.KEY_TYPE_PASSPHRASE
        ]
        if any(item.frame.doc_id != selected_id for item in selected_sheets):
            raise ApiCommandError(
                code=issue_codes.REBUILD_INVALID_POLICY,
                message="source passphrase shard frame doc_id does not match selected document",
                details={"stage": "source_shard_policy"},
            )
        if selected_sheets:
            passphrase_policy = _sheet_policy(
                selected_sheets,
                trust=RecoveryTrust(selected_id, selected_hash, sign_pub),
                key_type=sharding_module.KEY_TYPE_PASSPHRASE,
                secret_label="passphrase",
                require_quorum=False,
                stage="source_shard_policy",
                validated=validated_shards,
            )
    return passphrase_policy, signing_policy


def _sheet_policy(
    sheets: Sequence[DecodedShard],
    *,
    trust: RecoveryTrust,
    key_type: str,
    secret_label: str,
    require_quorum: bool,
    stage: str,
    validated: Sequence[DecodedShard],
) -> ShardingConfig | None:
    selected = tuple(item for item in sheets if item.payload.key_type == key_type)
    if not selected:
        return None
    if trust.sign_pub is None:
        raise ApiCommandError(
            code=issue_codes.REBUILD_INVALID_POLICY,
            message="rebuild cannot inherit shard policy without a verified root signing key",
            details={"stage": stage},
        )
    try:
        # Reuse inspection only for the same complete set and trusted identity.
        # A subset must still satisfy its own quorum and set-consistency checks.
        if not (
            set(selected) == set(validated)
            and all(
                item.frame.doc_id == trust.doc_id
                and item.payload.doc_hash == trust.doc_hash
                and item.payload.sign_pub == trust.sign_pub
                for item in selected
            )
        ):
            selected = validate_decoded_shards(
                selected,
                expected_doc_id=trust.doc_id,
                expected_doc_hash=trust.doc_hash,
                expected_sign_pub=trust.sign_pub,
                key_type=key_type,
                secret_label=secret_label,
                require_quorum=require_quorum,
            )
    except InsufficientShardError as exc:
        raise ApiCommandError(
            code=issue_codes.REBUILD_INVALID_POLICY,
            message=(
                f"root {secret_label} shards are under quorum; "
                f"need at least {exc.threshold}, found {exc.provided_count}"
            ),
        ) from exc
    except ValueError as exc:
        raise ApiCommandError(
            code=issue_codes.REBUILD_INVALID_POLICY,
            message=str(exc),
            details={"stage": stage},
        ) from exc
    first = selected[0].payload
    return ShardingConfig(first.threshold, first.share_count)


def rebuild(request: RebuildRequest) -> BackupResult:
    """Recover the chosen chain and publish its latest state as a standalone backup."""

    request = request.validated_snapshot()
    if issues := request.issues():
        raise TaskValidationError(issues[0])

    session = request.recovery_session
    report(Phase.SOURCE)
    root_dir = (
        _validated_rebuild_root_dir(request.backup_folder)
        if request.backup_folder is not None
        else None
    )
    report(Phase.OUTPUT)
    if root_dir is not None:
        _reject_rebuild_paths_inside_root(root_dir, request)

    recovery_request = RecoveryRequest(
        scan_paths=(root_dir,) if root_dir is not None else tuple(request.source_paths),
        expected_head_doc_hash=request.expected_head_doc_hash,
        **request.unlock_request_fields(),
    )
    recover_plan = plan_recovery_request(recovery_request, session=session)
    chain = _recover_rebuild_chain(recover_plan, session=session)
    manifest = chain.manifest

    sign_pub = (
        derive_public_key(manifest.signing_seed)
        if manifest.signing_seed is not None
        else (recover_plan.auth_payload.sign_pub if recover_plan.auth_payload is not None else None)
    )
    selected_extension_doc_hash = getattr(chain, "selected_extension_doc_hash", None)
    recovery, signing = _infer_recovery_sheet_settings(
        source_key_frames=recover_plan.loaded_source.sheet_frames,
        root_doc_id=recover_plan.doc_id,
        root_doc_hash=recover_plan.doc_hash,
        sign_pub=sign_pub,
        passphrase_shard_frames=recover_plan.shard_frames,
        selected_extension_doc_hash=selected_extension_doc_hash,
        validated_shards=(
            recover_plan.unlock.validated_shards if not recover_plan.allow_unsigned else ()
        ),
    )
    if manifest.sealed:
        signing = None
    if signing and recovery is None:
        raise ValueError(
            "root backup signing-key shards require passphrase shards; "
            "rebuild cannot preserve an invalid shard policy"
        )
    backup_plan = DocumentPlan(
        sealed=manifest.sealed,
        sharding=recovery,
        signing_seed_mode=SigningSeedMode.SHARDED if signing else SigningSeedMode.EMBEDDED,
        signing_seed_sharding=signing,
    )
    config = backup_config(
        request.config_path, request.paper_size, request.design, request.qr_chunk_size
    )
    input_files = [
        InputFile(
            source_path=None,
            relative_path=entry.path,
            data=data,
            mtime=entry.mtime,
        )
        for entry, data in chain.extracted
    ]
    result = run_backup(
        input_files=input_files,
        output_dir=request.output_dir,
        layout_debug_dir=request.layout_debug_dir,
        input_origin=manifest.input_origin,
        input_roots=manifest.input_roots,
        plan=backup_plan,
        passphrase=recover_plan.passphrase,
        config=config,
        signing_seed_override=None if manifest.sealed else manifest.signing_seed,
        payload_codec_override="auto",
        render_origin=DocumentOrigin(kind="rebuilt_backup"),
        publication_durability="required",
    )
    return replace(result, signing_key_preserved=not manifest.sealed)
