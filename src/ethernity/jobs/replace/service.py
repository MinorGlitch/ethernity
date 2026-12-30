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
    split_passphrase,
    split_signing_seed,
)
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.framing import Frame
from ethernity.extensions.errors import ExtensionRecoveryError
from ethernity.extensions.recovery import ChainRecoveryResult
from ethernity.jobs.replace.request import (
    ReplacementRecoveryRequest,
    require_replacement_recovery_output_available,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.documents import CreatedDocument, counted_documents
from ethernity.jobs.shared.events import (
    CommandError as ApiCommandError,
    Phase,
    report,
    report_checked_page,
    report_render_page,
)
from ethernity.jobs.shared.issues import TaskValidationError
from ethernity.jobs.shared.outputs import (
    commit_prepared_output_dir,
    discard_prepared_output_dir,
    ensure_directory,
)
from ethernity.jobs.shared.recovery import frame_inputs, inputs as recover_inputs
from ethernity.jobs.shared.recovery.keys import (
    InsufficientShardError,
    RecoveryTrust,
    signing_seed_from_shard_frames,
)
from ethernity.jobs.shared.recovery.planning import (
    RecoveryPlan,
    build_recovery_plan,
    normalize_recovery_request,
)
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery.source_state import LoadedRecoveryInputs
from ethernity.jobs.shared.requests import RecoveryRequest
from ethernity.jobs.shared.shard_rendering import ShardRenderContext, render_shard_documents
from ethernity.publication import create_sibling_staging_dir
from ethernity.render.layout_debug import resolve_layout_debug_dir
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin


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
    recover_args: RecoveryRequest
    loaded: LoadedRecoveryInputs
    signing_key_frames: tuple[Frame, ...]


@dataclass(frozen=True)
class ReplacementRecoveryMaterial:
    """Root credentials and selected version already verified by the consuming workflow."""

    trust: RecoveryTrust
    passphrase: str
    signing_seed: bytes
    signing_key_source: str
    selected_extension_index: int | None = None
    selected_extension_doc_hash: str | None = None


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
        raise TaskValidationError(issues[0])

    report(Phase.PLAN)
    state = _load_replacement_input_state(request)
    plan = _build_replacement_recovery_plan(request, state)
    if plan.auth_payload is None:
        raise ApiCommandError(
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
    if args.passphrase:
        loaded = replace(loaded, shard_frames=(), shard_fallback_files=(), shard_payload_files=())
    # Resolve the selected version before checking the fingerprint of the newest backup.
    return build_recovery_plan(
        loaded,
        replace(state.recover_args, expected_head_doc_hash=args.expected_head_doc_hash),
        session=args.recovery_session,
    )


def _load_replacement_input_state(args: ReplacementRecoveryRequest) -> _ReplacementInputState:
    config = load_app_config(args.config_path, paper_size=args.paper_size)
    config = apply_render_style(config, args.design)
    recover_args = _recovery_request_for_replacement(args)
    session = args.recovery_session
    loaded = session.load(recover_args)
    frames = list(loaded.source.frames)
    shard_frames = list(loaded.shard_frames)
    detected_signing_key_frames = recover_inputs.document_sheet_frames(
        frames, key_type=KEY_TYPE_SIGNING_SEED
    )
    frames, shard_frames = recover_inputs.route_document_frames(
        frames, shard_frames, passphrase=args.passphrase
    )
    with frame_inputs.scan_store(session.scans):
        given_signing_key_frames = _signing_key_shard_frames_from_args(args)
    signing_key_frames = [*detected_signing_key_frames, *given_signing_key_frames]
    return _ReplacementInputState(
        config=config,
        recover_args=recover_args,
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
        raise ApiCommandError(code=exc.code, message=str(exc), details=exc.details) from exc
    if (
        len(plan.import_documents) <= 1
        or plan.expected_head_doc_hash is not None
        or allow_stale_head
    ):
        return chain
    raise ApiCommandError(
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


def _recovery_request_for_replacement(args: ReplacementRecoveryRequest) -> RecoveryRequest:
    recovery_request = RecoveryRequest(
        **args.unlock_request_fields(),
        config_path=args.config_path,
        paper_size=args.paper_size,
        recovery_text_file=args.external_recovery_text_file,
        payloads_file=args.payloads_file,
        scan_paths=tuple(args.source_paths),
        frames=args.parsed_recovery_text().require_frames(),
        extension_index=args.extension_index,
        extension_doc_hash=args.extension_doc_hash,
    )
    return normalize_recovery_request(recovery_request)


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
    material = ReplacementRecoveryMaterial(
        trust=RecoveryTrust(plan.doc_id, plan.doc_hash, plan.auth_payload.sign_pub, False),
        passphrase=plan.passphrase,
        signing_seed=sign_priv,
        signing_key_source=signing_key_source,
        selected_extension_index=chain.selected_extension_index,
        selected_extension_doc_hash=chain.selected_extension_doc_hash,
    )
    return create_replacement_documents(
        material,
        config=config,
        args=args,
        passphrase_shard_frames=passphrase_shard_frames,
        signing_key_frames=signing_key_frames,
    )


def create_replacement_documents(
    material: ReplacementRecoveryMaterial,
    *,
    config: AppConfig,
    args: ReplacementRecoveryRequest,
    passphrase_shard_frames: Sequence[Frame] = (),
    signing_key_frames: Sequence[Frame] = (),
) -> ReplacementResult:
    """Generate sheets from verified credentials without reopening the backup."""
    # Add Files also calls this entry point with authenticated material and no recovery source.
    args = ReplacementRecoveryRequest.model_validate(args.model_dump(warnings=False), strict=True)
    if issues := args.replacement_option_issues():
        raise TaskValidationError(issues[0])
    if args.output_dir is None:
        raise ValueError("Choose where replacement shards will be saved.")
    sign_pub = derive_public_key(material.signing_seed)
    if material.trust.allow_unsigned or sign_pub != material.trust.sign_pub:
        raise ValueError("signing key does not match the authenticated backup")

    passphrase_resolution, shard_payloads = _make_shards(
        material, args, passphrase_shard_frames, sign_pub, signing=False
    )
    signing_resolution, signing_key_payloads = _make_shards(
        material, args, signing_key_frames, sign_pub, signing=True
    )
    report(Phase.OUTPUT)
    output_dir = require_replacement_recovery_output_available(args.output_dir)
    ensure_directory(output_dir.parent, exist_ok=True)
    staging_output_dir = str(create_sibling_staging_dir(output_dir))
    try:
        layout_debug_dir = resolve_layout_debug_dir(
            args.layout_debug_dir,
            forbidden_dirs={
                "final output": output_dir,
                "staging output": staging_output_dir,
            },
        )
        render_service = RenderService(
            config, on_page=report_render_page, on_checked_page=report_checked_page
        )
        qr_payload_codec = config.cli_defaults.backup.qr_payload_codec
        cancellation_point()
        report(Phase.RENDER)
        shard_paths, signing_key_shard_paths = render_shard_documents(
            shard_payloads,
            signing_key_payloads,
            context=ShardRenderContext(
                doc_id=material.trust.doc_id,
                output_dir=staging_output_dir,
                render_service=render_service,
                layout_debug_dir=layout_debug_dir,
                qr_payload_codec=qr_payload_codec,
                origin=DocumentOrigin(kind="replacement_recovery"),
            ),
        )
        commit_prepared_output_dir(staging_output_dir, output_dir)
    except BaseException:
        discard_prepared_output_dir(staging_output_dir)
        raise

    notes = _legacy_replacement_notes(
        passphrase_resolution=passphrase_resolution,
        signing_resolution=signing_resolution,
        args=args,
    )

    return ReplacementResult(
        doc_id=material.trust.doc_id,
        doc_hash=material.trust.doc_hash,
        output_dir=output_dir,
        shard_paths=tuple(output_dir / Path(path).name for path in shard_paths),
        signing_key_shard_paths=tuple(
            output_dir / Path(path).name for path in signing_key_shard_paths
        ),
        signing_key_source=material.signing_key_source,
        notes=notes,
        selected_extension_index=material.selected_extension_index,
        selected_extension_doc_hash=material.selected_extension_doc_hash,
    )


def _make_shards(
    material: ReplacementRecoveryMaterial,
    args: ReplacementRecoveryRequest,
    frames: Sequence[Frame],
    sign_pub: bytes,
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
        payloads = split_passphrase(
            material.passphrase,
            threshold=args.recovery_threshold,
            shares=args.recovery_document_count,
            doc_hash=material.trust.doc_hash,
            sign_priv=seed,
            sign_pub=sign_pub,
        )
    return _ReplacementShardResolution(), payloads


def _signing_key_shard_frames_from_args(args: ReplacementRecoveryRequest) -> list[Frame]:
    if not args.signing_key_recovery_payload_files and not args.signing_key_recovery_documents:
        return []
    inputs = RecoveryRequest(
        shard_payload_files=args.signing_key_recovery_payload_files,
        shard_scan_paths=args.signing_key_recovery_documents,
    )
    frames, *_ = recover_inputs.load_shard_frames(inputs)
    return frames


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
        raise ApiCommandError(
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
