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

"""Publish prepared extension documents."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from ethernity.core.execution_control import cancellation_point
from ethernity.extensions.staging import (
    preflight_extension_publish_target,
    validate_staged_extension_dir,
)
from ethernity.jobs.add_files import (
    output_settings as add_files_output_settings,
    rendering as add_files_rendering,
)
from ethernity.jobs.add_files.capacity import require_rebuildable_result
from ethernity.jobs.add_files.document_validation import validate_staged_extension_documents
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.models import (
    EncryptedExtension,
    ExtensionOutputSettings,
    ExtensionPublication,
    ExtensionRenderResult,
    PreparedAddFilesRun,
    PublishedExtensionResult,
)
from ethernity.jobs.add_files.prepare import (
    encrypt_prepared_extension_document,
    prepare_extension_publish,
)
from ethernity.jobs.shared import events, issue_codes
from ethernity.publication import (
    publish_staged_directory,
)


@dataclass(frozen=True)
class AssessedAddFilesRun:
    """Authenticated, encrypted extension state approved for execution."""

    prepared: PreparedAddFilesRun
    output_settings: ExtensionOutputSettings
    encrypted: EncryptedExtension

    def __deepcopy__(self, _memo: dict[int, object]) -> AssessedAddFilesRun:
        """Keep one immutable reviewed payload across task snapshot copies."""

        return self


def _publish_staged_extension(
    plan: ExtensionPublication,
    *,
    output_settings: ExtensionOutputSettings,
) -> PublishedExtensionResult:
    """Render into a staged extension directory, validate, and promote atomically."""

    staging_dir = plan.paths.staging_dir
    validate_phase_emitted = False

    def _validate_staging(path) -> None:
        cancellation_point()
        nonlocal validate_phase_emitted
        if not validate_phase_emitted:
            events.report(events.Phase.VALIDATE)
            validate_phase_emitted = True
        if path != plan.paths.staging_dir:
            raise ValueError("publication staging path does not match the planned output")
        validate_staged_extension_dir(plan.paths)

    def _populate() -> ExtensionRenderResult:
        events.report(events.Phase.RENDER)
        rendered = add_files_rendering.render_extension_documents(
            plan,
            output_settings=output_settings,
        )
        cancellation_point()
        return rendered

    def _validate_result(rendered: ExtensionRenderResult) -> None:
        validate_staged_extension_documents(plan, rendered)
        cancellation_point()
        events.report(events.Phase.PUBLISH)
        events.emit_finalizing()

    publish_result = publish_staged_directory(
        staging_dir=staging_dir,
        final_dir=plan.paths.final_dir,
        populate=_populate,
        validate_staging=_validate_staging,
        validate_result=_validate_result,
        durability="required",
    )
    final_dir = publish_result.final_dir
    cancellation_point()

    return PublishedExtensionResult(
        index=plan.prepared.next_index,
        doc_id=plan.encrypted.doc_id,
        doc_hash=plan.encrypted.doc_hash,
        final_dir=final_dir,
        qr_document_path=final_dir / plan.paths.qr_document_path.name,
        recovery_document_path=final_dir / plan.paths.recovery_document_path.name,
    )


def assess_prepared_add_files(
    prepared: PreparedAddFilesRun,
) -> AssessedAddFilesRun:
    """Assemble and encrypt an extension without rendering publication files."""

    output_settings = add_files_output_settings.resolve_add_files_output_settings(prepared)
    _preflight_prepared_extension_publish_target(prepared)
    encrypted = encrypt_prepared_extension_document(prepared)
    require_rebuildable_result(prepared, encrypted.built)
    return AssessedAddFilesRun(
        prepared=prepared,
        output_settings=output_settings,
        encrypted=encrypted,
    )


def execute_assessed_add_files(assessed: AssessedAddFilesRun) -> PublishedExtensionResult:
    """Publish the exact payload and output settings approved by assessment."""

    prepared = assessed.prepared
    _preflight_prepared_extension_publish_target(prepared)
    require_rebuildable_result(prepared, assessed.encrypted.built)
    publish = prepare_extension_publish(
        prepared, encrypted=assessed.encrypted, nonce=secrets.token_hex(4)
    )
    return _publish_staged_extension(publish, output_settings=assessed.output_settings)


def _preflight_prepared_extension_publish_target(prepared: PreparedAddFilesRun) -> None:
    output_dir = prepared.request.output_dir
    if not output_dir:
        raise AddFilesError(
            code=issue_codes.EXTENSION_PUBLISH_TARGET_INVALID,
            message="Add Files requires an output directory",
            details={"stage": "publish_target"},
        )
    try:
        preflight_extension_publish_target(output_dir)
    except ValueError as exc:
        raise AddFilesError(
            code=issue_codes.EXTENSION_PUBLISH_TARGET_INVALID,
            message=str(exc),
            details={"stage": "publish_target"},
        ) from exc


__all__ = [
    "AssessedAddFilesRun",
    "assess_prepared_add_files",
    "execute_assessed_add_files",
]
