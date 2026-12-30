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

"""Plan, publish, and create recovery sheets for an update."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

from ethernity.jobs.add_files.errors import AddFilesIssue, AddFilesWorkflowError
from ethernity.jobs.add_files.execution import (
    AssessedAddFilesRun,
    assess_prepared_add_files,
    execute_assessed_add_files,
)
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.prepare import prepare_add_files_run
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace.request import (
    ReplacementRecoveryRequest,
    require_replacement_recovery_output_available,
)
from ethernity.jobs.replace.service import (
    ReplacementRecoveryMaterial,
    create_replacement_documents,
)
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.documents import CreatedDocument, counted_documents
from ethernity.jobs.shared.issues import TaskIssue, TaskValidationError


@dataclass(frozen=True)
class AddFilesAssessment:
    """The validated update and any issues that prevent publication."""

    request: AddFilesRequest
    assessed: AssessedAddFilesRun | None = None
    recovery_sheet_output_dir: Path | None = None
    issues: tuple[AddFilesIssue, ...] = ()

    @property
    def ready(self) -> bool:
        return self.assessed is not None and not self.issues

    def prepared_key(self) -> bytes:
        """Bind approval to the resolved destination and choices visible to callers."""

        assert self.assessed is not None
        fields = self.assessed.prepared.request.model_dump_json()
        return hashlib.sha256(fields.encode()).digest()


@dataclass(frozen=True)
class RecoverySheetCreationResult:
    """Recovery-sheet creation can fail after the update has been published."""

    status: Literal["not_requested", "created", "failed"] = "not_requested"
    paths: tuple[Path, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class AddFilesExecutionResult:
    """An update's publication result and optional recovery sheets."""

    executed: PublishedExtensionResult
    recovery_sheets: RecoverySheetCreationResult = RecoverySheetCreationResult()

    @property
    def partial(self) -> bool:
        return self.recovery_sheets.status == "failed"

    @property
    def doc_hash(self) -> str:
        return self.executed.doc_hash.hex()

    @property
    def output_paths(self) -> tuple[Path, ...]:
        return (
            self.executed.qr_document_path,
            self.executed.recovery_document_path,
            *self.recovery_sheets.paths,
        )

    @property
    def recovery_check_paths(self) -> tuple[Path, ...]:
        return (self.executed.qr_document_path, *self.recovery_sheets.paths)

    @cached_property
    def documents(self) -> tuple[CreatedDocument, ...]:
        return counted_documents(
            (
                ("backup", (self.executed.qr_document_path,)),
                ("guide", (self.executed.recovery_document_path,)),
                ("sheet", self.recovery_sheets.paths),
            )
        )


def prepare_review(request: AddFilesRequest, *, force: bool = False) -> tuple[TaskIssue, ...]:
    """Keep one assessment for preview and publication, until the request or settings change."""

    if force:
        request.clear_review()
    issues = request.issues()
    if issues or request.assessment is not None:
        return issues
    key = request.assessment_key()
    request.store_review(key, assess_add_files(request))
    issue = request.assessment_issue
    return (issue,) if issue else ()


def assess_add_files(request: AddFilesRequest) -> AddFilesAssessment:
    """Plan and validate a request without publishing files."""

    # A missing or unreadable settings file prevents planning, before any source is checked.
    request = request.with_resolved_base_dir()
    try:
        prepared = prepare_add_files_run(request)
        assessed = assess_prepared_add_files(prepared)
    except AddFilesWorkflowError as exc:
        return AddFilesAssessment(request=request, issues=(exc.issue,))
    except (OSError, RuntimeError, ValueError) as exc:
        issue = AddFilesIssue(code=issue_codes.RUNTIME_ERROR, message=str(exc))
        return AddFilesAssessment(request=request, issues=(issue,))

    request = prepared.request
    output_dir = _recovery_sheet_output_dir(request, assessed)
    issues: tuple[AddFilesIssue, ...] = ()
    if output_dir is not None:
        try:
            require_replacement_recovery_output_available(output_dir)
        except ValueError:
            issue = AddFilesIssue(
                code=issue_codes.ADD_FILES_RECOVERY_OUTPUT_EXISTS,
                message=(
                    f"The shard folder already exists: "
                    f"{output_dir}. Remove it or leave new shards off."
                ),
                details={"path": str(output_dir)},
            )
            issues = (issue,)

    return AddFilesAssessment(
        request=request,
        assessed=assessed,
        recovery_sheet_output_dir=output_dir,
        issues=issues,
    )


def add_files(request: AddFilesRequest) -> AddFilesExecutionResult:
    """Publish the exact payload approved by a successful assessment."""

    # Recheck unchecked copies and rejected assignments without losing the review or session.
    checked = AddFilesRequest.model_validate(request.model_dump(warnings=False), strict=True)
    # A direct call can prepare its own payload. An approved one must never be replaced silently.
    issues = request.issues() if request.has_review else prepare_review(request)
    if issues:
        raise TaskValidationError(issues[0])
    assessment = request.assessment
    if assessment is None or assessment.assessed is None:
        raise TaskValidationError(
            TaskIssue(
                code="ADD_FILES_REVIEW_CHANGED",
                message="The update or its settings changed. Review it again before saving.",
            )
        )

    try:
        executed = execute_assessed_add_files(assessment.assessed)
    except (OSError, RuntimeError, ValueError) as exc:
        raise AddFilesWorkflowError(code=issue_codes.RUNTIME_ERROR, message=str(exc)) from exc

    # A progress callback may have edited the exposed request during publication.
    sheets = _create_recovery_sheets(
        assessment.assessed, executed, assessment.recovery_sheet_output_dir, checked
    )
    result = AddFilesExecutionResult(executed, sheets)
    # Inspect the saved files once in the worker while it can still handle disk errors.
    _ = result.documents
    return result


def _recovery_sheet_output_dir(
    request: AddFilesRequest,
    assessed: AssessedAddFilesRun,
) -> Path | None:
    if not request.create_recovery_sheets or request.output_dir is None:
        return None
    update_folder = request.output_dir.expanduser()
    update_name = update_folder.name or "update"
    sheets_parent = update_folder.parent / f"{update_name}-recovery-sheets"
    return sheets_parent / f"replacement-recovery-{assessed.encrypted.doc_id.hex()}"


def _create_recovery_sheets(
    assessed: AssessedAddFilesRun,
    executed: PublishedExtensionResult,
    output_dir: Path | None,
    request: AddFilesRequest,
) -> RecoverySheetCreationResult:
    if output_dir is None:
        return RecoverySheetCreationResult()

    try:
        prepared = assessed.prepared
        config = assessed.output_settings.config
        recovery_request = ReplacementRecoveryRequest(
            output_dir=output_dir,
            recovery_threshold=request.recovery_threshold,
            recovery_document_count=request.recovery_sheet_count,
        )
        material = ReplacementRecoveryMaterial(
            trust=prepared.plan.signing_key.trust,
            passphrase=prepared.encryption_passphrase,
            signing_seed=prepared.signing_seed,
            signing_key_source="embedded signing seed",
            selected_extension_index=executed.index,
            selected_extension_doc_hash=executed.doc_hash.hex(),
        )
        result = create_replacement_documents(material, config=config, args=recovery_request)
    except Exception as exc:
        return RecoverySheetCreationResult(status="failed", error=str(exc))

    return RecoverySheetCreationResult(status="created", paths=result.shard_paths)


__all__ = [
    "assess_add_files",
    "add_files",
    "prepare_review",
    "AddFilesAssessment",
    "AddFilesExecutionResult",
    "AddFilesIssue",
    "AddFilesRequest",
    "AddFilesWorkflowError",
    "RecoverySheetCreationResult",
]
