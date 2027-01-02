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

"""Create replacement recovery documents for an existing backup."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import cast

from ethernity.config import AppConfig, apply_render_style, load_app_config
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.sharding import (
    KEY_TYPE_PASSPHRASE,
    KEY_TYPE_SIGNING_SEED,
    LEGACY_SHARD_VERSION,
    ShardPayload,
    create_replacement_shards,
    split_signing_seed,
)
from ethernity.encoding.framing import Frame
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.documents import CreatedDocument, counted_documents
from ethernity.jobs.shared.events import CommandError, Phase, report
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery import frame_inputs, inputs as recover_inputs
from ethernity.jobs.shared.recovery.keys import (
    InsufficientShardError,
    RecoveryTrust,
    signing_seed_from_shard_frames,
)
from ethernity.jobs.shared.recovery.planning import (
    RecoveryPlan,
    checked_extension_hash,
    inspect_loaded_recovery,
    plan_from_inspection,
)
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import LoadedRecoveryInputs
from ethernity.jobs.shared.recovery_sheets import SheetCredentials, publish_shards


@dataclass(frozen=True)
class _ReplacementShardResolution:
    payloads: tuple[ShardPayload, ...] = ()
    provided_count: int = 0
    threshold: int | None = None
    shard_version: int | None = None

    @property
    def under_quorum(self) -> bool:
        return self.threshold is not None and self.provided_count < self.threshold

    @property
    def uses_legacy_shards(self) -> bool:
        return self.shard_version == LEGACY_SHARD_VERSION


@dataclass(frozen=True)
class _ReplacementInputState:
    config: AppConfig
    loaded: LoadedRecoveryInputs
    signing_key_frames: tuple[Frame, ...]


@dataclass(frozen=True)
class ReplacementResult:
    doc_id: bytes
    doc_hash: bytes
    output_dir: Path
    shard_paths: tuple[Path, ...]
    signing_key_shard_paths: tuple[Path, ...]
    signing_key_source: str
    notes: tuple[str, ...] = ()
    selected_extension_index: int | None = None
    selected_extension_doc_hash: str | None = None

    @property
    def output_paths(self) -> tuple[Path, ...]:
        return (*self.shard_paths, *self.signing_key_shard_paths)

    @cached_property
    def documents(self) -> tuple[CreatedDocument, ...]:
        return counted_documents(
            (
                ("sheet", self.shard_paths),
                ("signing_sheet", self.signing_key_shard_paths),
            )
        )


def replace_recovery_docs(request: ReplacementRecoveryRequest) -> ReplacementResult:
    """Create replacement documents from an authenticated backup and selected version."""

    request = request.validated_snapshot()
    if issues := request.issues():
        raise JobValidationError(issues[0])

    report(Phase.PLAN)
    request.extension_doc_hash = checked_extension_hash(
        request.extension_index, request.extension_doc_hash
    )
    state = _load_replacement_input_state(request)
    plan = _build_replacement_recovery_plan(request, state)
    if plan.auth_payload is None:
        raise CommandError(
            code=issue_codes.AUTH_REQUIRED,
            message=(
                "replacement recovery requires an authenticated backup input with an AUTH payload"
            ),
        )
    cancellation_point()

    report(Phase.GENERATE)
    result = _replacement_from_plan(
        plan=plan,
        config=state.config,
        args=request,
        passphrase_shard_frames=list(state.loaded.shard_frames),
        signing_key_frames=list(state.signing_key_frames),
    )
    _ = result.documents
    return result


def _build_replacement_recovery_plan(
    args: ReplacementRecoveryRequest, state: _ReplacementInputState
) -> RecoveryPlan:
    # Old sheets are still required to make compatible replacements. A supplied
    # passphrase unlocks the backup independently, without using those sheets.
    loaded = state.loaded
    if args.inputs.passphrase:
        loaded = replace(loaded, shard_frames=())
    # Resolve the selected version before checking the fingerprint of the newest backup.
    inspection = inspect_loaded_recovery(
        loaded, args.inputs, strict=True, session=args.recovery_session
    )
    return plan_from_inspection(
        inspection,
        extension_index=args.extension_index,
        extension_doc_hash=args.extension_doc_hash,
        expected_head_doc_hash=args.expected_head_doc_hash,
    )


def _load_replacement_input_state(args: ReplacementRecoveryRequest) -> _ReplacementInputState:
    config = load_app_config(args.config_path, paper_size=args.paper_size)
    config = apply_render_style(config, args.design)
    session = args.recovery_session
    loaded = session.load(args.inputs.prefer_pasted_text())
    frames = list(loaded.source.frames)
    shard_frames = list(loaded.shard_frames)
    detected_signing_key_frames = recover_inputs.document_sheet_frames(
        frames, key_type=KEY_TYPE_SIGNING_SEED
    )
    frames, shard_frames = recover_inputs.route_document_frames(
        frames, shard_frames, passphrase=args.inputs.passphrase
    )
    with frame_inputs.scan_store(session.scans):
        given_signing_key_frames = _signing_key_shard_frames_from_args(args)
    signing_key_frames = [*detected_signing_key_frames, *given_signing_key_frames]
    return _ReplacementInputState(
        config=config,
        loaded=replace(
            loaded,
            source=replace(loaded.source, frames=tuple(frames)),
            shard_frames=tuple(shard_frames),
        ),
        signing_key_frames=tuple(signing_key_frames),
    )


def _recover_replacement_chain(
    plan: RecoveryPlan, *, allow_stale_head: bool, session: RecoverySession
) -> ChainRecoveryResult:
    try:
        chain = session.recover_chain(plan)
    except ExtensionRecoveryError as exc:
        raise CommandError(code=exc.code, message=str(exc), details=exc.details) from exc
    if (
        len(plan.import_documents) <= 1
        or plan.expected_head_doc_hash is not None
        or allow_stale_head
    ):
        return chain
    raise CommandError(
        code=issue_codes.RECOVERY_HEAD_UNTRUSTED,
        message=(
            "replacement recovery cannot prove the supplied set is the latest chain state; "
            "provide an expected latest backup fingerprint or acknowledge that newer documents "
            "may be missing"
        ),
        details={
            "stage": "selection",
            "validated_head_index": chain.selected_extension_index or 0,
            "validated_head_doc_hash": chain.selected_extension_doc_hash or plan.doc_hash.hex(),
            "freshness_scope": "supplied_carriers_only",
            "required_acknowledgement": "--allow-stale-head",
        },
    )


def _replacement_from_plan(
    *,
    plan: RecoveryPlan,
    config: AppConfig,
    args: ReplacementRecoveryRequest,
    passphrase_shard_frames: list[Frame],
    signing_key_frames: list[Frame],
) -> ReplacementResult:
    chain = _recover_replacement_chain(
        plan,
        allow_stale_head=args.allow_stale_head,
        session=args.recovery_session,
    )
    if plan.auth_payload is None:
        raise ValueError("replacement recovery requires a verified root AUTH payload")
    sign_priv, signing_key_source = _recover_signing_seed(
        manifest_signing_seed=chain.manifest.signing_seed,
        signing_key_frames=signing_key_frames,
        doc_id=plan.doc_id,
        doc_hash=plan.doc_hash,
        expected_sign_pub=plan.auth_payload.sign_pub,
    )
    material = SheetCredentials(
        trust=RecoveryTrust(plan.doc_id, plan.doc_hash, plan.auth_payload.sign_pub, False),
        passphrase=plan.passphrase,
        signing_seed=sign_priv,
    )
    if args.output_dir is None:
        raise ValueError("Choose where replacement shards will be saved.")
    passphrase_resolution, shard_payloads = _make_shards(
        material, args, passphrase_shard_frames, signing=False
    )
    signing_resolution, signing_key_payloads = _make_shards(
        material, args, signing_key_frames, signing=True
    )
    output_dir = args.output_dir.expanduser()
    shard_paths, signing_key_shard_paths = publish_shards(
        shard_payloads,
        signing_key_payloads,
        doc_id=plan.doc_id,
        config=config,
        output_dir=output_dir,
    )
    notes = _legacy_replacement_notes(
        passphrase_resolution=passphrase_resolution,
        signing_resolution=signing_resolution,
        args=args,
    )

    return ReplacementResult(
        doc_id=material.trust.doc_id,
        doc_hash=material.trust.doc_hash,
        output_dir=output_dir,
        shard_paths=shard_paths,
        signing_key_shard_paths=signing_key_shard_paths,
        signing_key_source=signing_key_source,
        notes=notes,
        selected_extension_index=chain.selected_extension_index,
        selected_extension_doc_hash=chain.selected_extension_doc_hash,
    )


def _make_shards(
    material: SheetCredentials,
    args: ReplacementRecoveryRequest,
    frames: Sequence[Frame],
    *,
    signing: bool,
) -> tuple[_ReplacementShardResolution, list[ShardPayload]]:
    """Either extend one verified set or split the corresponding secret into a fresh set."""

    if signing:
        enabled = args.makes_signing_key_sheets
        replacements = args.signing_key_replacement_count
    else:
        enabled = args.create_passphrase_recovery
        replacements = args.passphrase_replacement_count
    if not enabled:
        return _ReplacementShardResolution(), []

    seed = material.signing_seed
    sign_pub = material.trust.sign_pub
    assert sign_pub is not None
    if replacements is not None:
        label = "signing key" if signing else "passphrase"
        resolution = _replacement_payloads_from_frames(
            frames,
            doc_id=material.trust.doc_id,
            doc_hash=material.trust.doc_hash,
            sign_pub=sign_pub,
            key_type=KEY_TYPE_SIGNING_SEED if signing else KEY_TYPE_PASSPHRASE,
            secret_label=label,
        )
        _require_replacement_payloads(resolution, secret_label=label)
        return resolution, create_replacement_shards(
            list(resolution.payloads), count=replacements, sign_priv=seed
        )

    if signing:
        threshold, count = args.signing_key_recovery_quorum()
        payloads = split_signing_seed(
            seed,
            threshold=threshold,
            shares=count,
            doc_hash=material.trust.doc_hash,
            sign_priv=seed,
            sign_pub=sign_pub,
        )
    else:
        payloads = material.passphrase_shards(
            threshold=args.recovery_threshold, count=args.recovery_document_count
        )
    return _ReplacementShardResolution(), payloads


def _signing_key_shard_frames_from_args(args: ReplacementRecoveryRequest) -> list[Frame]:
    if not args.signing_key_recovery_payload_files and not args.signing_key_recovery_documents:
        return []
    return recover_inputs.load_shard_frames(
        args.signing_key_recovery_payload_files, args.signing_key_recovery_documents
    )


def _recover_signing_seed(
    *,
    manifest_signing_seed: bytes | None,
    signing_key_frames: list[Frame],
    doc_id: bytes,
    doc_hash: bytes,
    expected_sign_pub: bytes,
) -> tuple[bytes, str]:
    if manifest_signing_seed is not None:
        return manifest_signing_seed, "embedded signing seed"
    if not signing_key_frames:
        raise CommandError(
            code=issue_codes.SIGNING_KEY_SHARDS_REQUIRED,
            message=(
                "backup is sealed; provide signing-key shard inputs to create new shard documents"
            ),
        )
    signing_seed = signing_seed_from_shard_frames(
        signing_key_frames,
        expected_doc_id=doc_id,
        expected_doc_hash=doc_hash,
        expected_sign_pub=expected_sign_pub,
        allow_unsigned=False,
    )
    return signing_seed, "signing-key shards"


def _replacement_payloads_from_frames(
    frames: Sequence[Frame],
    *,
    doc_id: bytes,
    doc_hash: bytes,
    sign_pub: bytes,
    key_type: str,
    secret_label: str,
) -> _ReplacementShardResolution:
    if not frames:
        return _ReplacementShardResolution()
    try:
        payloads = RecoveryTrust(doc_id, doc_hash, sign_pub, False).validated_shards(
            frames, key_type=key_type, secret_label=secret_label
        )
    except InsufficientShardError as exc:
        return _ReplacementShardResolution(
            provided_count=exc.provided_count,
            threshold=exc.threshold,
            shard_version=exc.shard_version,
        )
    return _ReplacementShardResolution(
        payloads=tuple(payloads),
        shard_version=payloads[0].version if payloads else None,
    )


def _legacy_replacement_notes(
    *,
    passphrase_resolution: _ReplacementShardResolution,
    signing_resolution: _ReplacementShardResolution,
    args: ReplacementRecoveryRequest,
) -> tuple[str, ...]:
    notes: list[str] = []
    if args.passphrase_replacement_count is not None and passphrase_resolution.uses_legacy_shards:
        notes.append(
            "Legacy v1 passphrase shards detected. Compatible replacements stay on v1; "
            "prefer creating a full new passphrase shard set to migrate to shard payload v2."
        )
    if args.signing_key_replacement_count is not None and signing_resolution.uses_legacy_shards:
        notes.append(
            "Legacy v1 signing-key shards detected. Compatible replacements stay on v1; "
            "prefer creating a full new signing-key shard set to migrate to shard payload v2."
        )
    return tuple(notes)


def _require_replacement_payloads(
    resolution: _ReplacementShardResolution,
    *,
    secret_label: str,
) -> None:
    if resolution.payloads:
        return
    if resolution.under_quorum:
        threshold = cast(int, resolution.threshold)
        raise ValueError(
            f"cannot create compatible replacement {secret_label} shards: "
            f"need at least {threshold} validated shard(s), got {resolution.provided_count}"
            f"{_legacy_replacement_resolution_hint(resolution, secret_label=secret_label)}"
        )
    raise ValueError(
        f"cannot create compatible replacement {secret_label} shards: "
        f"provide existing {secret_label} shard inputs"
    )


def _legacy_replacement_resolution_hint(
    resolution: _ReplacementShardResolution,
    *,
    secret_label: str,
) -> str:
    if not resolution.uses_legacy_shards:
        return ""
    return (
        f". Existing {secret_label} shards are legacy v1; compatible replacements stay on v1, "
        f"so create a fresh {secret_label} shard set to migrate to shard payload v2"
    )
