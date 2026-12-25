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

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, PrivateAttr

from ethernity.tasks.common_sections import unlock_section
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.models import (
    PreviewItem,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskResultDetail,
    TaskSection,
    TaskValidation,
)
from ethernity.tasks.presentation.recovery import (
    recovery_text_summary,
    signature_source_summary,
    unlock_input_summary,
)
from ethernity.tasks.recovery_inputs import (
    has_recovery_source,
    has_unlock_inputs,
)
from ethernity.tasks.source_assessment import (
    ContentRecoveryTaskState,
    SourceSelection,
)
from ethernity.workflows.execution import execute_recovery
from ethernity.workflows.recovery.service import RestoreInventory, inspect_restore_inventory
from ethernity.workflows.shared.outputs import validate_recovery_directory
from ethernity.workflows.shared.requests import RecoveryRequest
from ethernity.workflows.shared.source_files import source_files_version

RestoreTarget = Literal["latest", "original", "specific_update"]


@dataclass(frozen=True, slots=True, repr=False)
class InspectionKey:
    """Separate immediate input changes from disk revisions read by a worker."""

    inputs: tuple[object, ...]
    source_version: str | None
    sheet_version: str | None


class RestoreTaskState(ContentRecoveryTaskState):
    """Beginner-facing state for restoring files."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    target: RestoreTarget = "latest"
    extension_index: int | None = None
    extension_doc_hash: str | None = None
    output_path: Path | None = None
    allow_unsigned: bool = False

    _credential_revision: object = PrivateAttr(default_factory=object)

    def __setattr__(self, name: str, value: object) -> None:
        changed = name in {"passphrase", "recovery_text"} and value != getattr(self, name)
        super().__setattr__(name, value)
        if changed:
            self._credential_revision = object()

    def inspection_inputs(self) -> tuple[object, ...]:
        """Invalidate a displayed inventory immediately without storing secrets in the view."""
        return (
            self._credential_revision,
            tuple(self.source_paths),
            self.config_path,
            self.recovery_text_file,
            self.payloads_file,
            self.auth_text_file,
            self.auth_payloads_file,
            self.allow_unsigned,
            tuple(self.recovery_documents),
            tuple(self.recovery_payload_files),
            self.target,
            self.extension_index,
            self.extension_doc_hash,
            self.expected_head_doc_hash,
        )

    async def read_sheet_version(self) -> str | None:
        carriers = (*self.recovery_documents, *self.recovery_payload_files)
        return await asyncio.to_thread(source_files_version, carriers) if carriers else None

    def inspection_key(self, *, sheet_version: str | None = None) -> InspectionKey:
        source = self.source_assessment_request()
        carriers = (*self.recovery_documents, *self.recovery_payload_files)
        if carriers and sheet_version is None:
            sheet_version = source_files_version(carriers)
        return InspectionKey(
            self.inspection_inputs(), source.key if source else None, sheet_version
        )

    def sections(self) -> tuple[TaskSection, ...]:
        destination_issue = self._destination_issue()
        source_error = self.parsed_recovery_text(allow_unsigned=self.allow_unsigned).error
        return (
            self.source_section(
                "Backup source",
                source_error,
                self._source_summary() if has_recovery_source(self) else "Choose backup documents.",
            ),
            unlock_section(self, "Unlock"),
            TaskSection(
                key="target",
                title="Version",
                status="ready",
                summary=self._target_summary(),
                action_label="Change target",
            ),
            TaskSection(
                key="output",
                title="Destination",
                status=(
                    "missing"
                    if self.output_path is None
                    else "blocked"
                    if destination_issue
                    else "ready"
                ),
                summary=(
                    "No restore folder selected."
                    if self.output_path is None
                    else destination_issue.message
                    if destination_issue
                    else display_path(self.output_path)
                ),
                action_label="Choose restore folder...",
            ),
        )

    def validate_task(self) -> TaskValidation:
        issues: list[TaskIssue] = []
        if not has_recovery_source(self):
            issues.append(
                TaskIssue(
                    code="RESTORE_SOURCE_REQUIRED",
                    message="Choose backup documents.",
                    section="source",
                )
            )
        issues.extend(
            self.recovery_text_issues(
                "RESTORE_RECOVERY_TEXT_INVALID", allow_unsigned=self.allow_unsigned
            )
        )
        if not has_unlock_inputs(self):
            issues.append(
                TaskIssue(
                    code="RESTORE_UNLOCK_REQUIRED",
                    message="Enter a passphrase or load recovery sheets or exported recovery data.",
                    section="unlock",
                )
            )
        if self.output_path is None:
            issues.append(
                TaskIssue(
                    code="RESTORE_OUTPUT_REQUIRED",
                    message="Choose where recovered files will be written.",
                    section="output",
                )
            )
        if destination_issue := self._destination_issue():
            issues.append(destination_issue)
        if (
            self.target == "specific_update"
            and self.extension_index is None
            and self.extension_doc_hash is None
        ):
            issues.append(
                TaskIssue(
                    code="RESTORE_UPDATE_REQUIRED",
                    message="Choose the backup update to restore.",
                    section="target",
                )
            )
        if self.auth_text_file is not None and self.auth_payloads_file is not None:
            issues.append(
                TaskIssue(
                    code="RESTORE_SIGNATURE_SOURCE_CONFLICT",
                    message="Choose either signature text or a signature payload, not both.",
                    section="source",
                )
            )
        return self.validation_with_source_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection(
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
            allow_unsigned=self.allow_unsigned,
        )

    def preview(self) -> TaskPreview:
        warnings: list[TaskIssue] = []
        if self.allow_unsigned:
            warnings.append(
                TaskIssue(
                    code="RESTORE_UNSIGNED_ALLOWED",
                    message="Unsigned backups are allowed. Their authenticity cannot be checked.",
                    severity="warning",
                    section="authentication",
                )
            )
        return TaskPreview(
            title="Files to restore",
            items=(
                PreviewItem(label="Backup source", detail=self._source_summary()),
                PreviewItem(label="Latest fingerprint", detail=self._expected_head_summary()),
                PreviewItem(label="Unlock", detail=unlock_input_summary(self)),
                PreviewItem(label="Version", detail=self._target_summary()),
                PreviewItem(label="Signature check", detail=self._authentication_summary()),
                PreviewItem(
                    label="Verification source",
                    detail=signature_source_summary(self.auth_text_file, self.auth_payloads_file),
                ),
            ),
            warnings=tuple(warnings),
        )

    def execution_plan(self) -> TaskExecutionPlan:
        output_paths = (self.output_path,) if self.output_path is not None else ()
        return TaskExecutionPlan(
            summary=self._execution_summary(),
            read_paths=self._read_paths(),
            output_paths=output_paths,
            writes_files=True,
            safety_notes=self._destination_safety_notes(),
            trust_notes=(
                f"Signature check: {self._authentication_summary()}",
                "Verification source: "
                f"{signature_source_summary(self.auth_text_file, self.auth_payloads_file)}",
                f"Latest fingerprint: {self._expected_head_summary()}",
            ),
            recovery_notes=(f"Unlock: {unlock_input_summary(self)}",),
        )

    def inspect_files(self) -> RestoreInventory:
        """Read the selected version independently of the destination and execution session."""
        for issue in self.validate_task().issues:
            if issue.severity == "error" and issue.section != "output":
                raise ValueError(issue.message)
        return inspect_restore_inventory(replace(self.to_recovery_request(), output_path=None))

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Restore is not ready.")

        result = execute_recovery(self.to_recovery_request(), session=self.recovery_session)
        return TaskExecutionResult(
            status="succeeded",
            message="Files restored.",
            output_paths=result.written_paths,
            next_steps=(
                "Check the restored files before deleting any scans or backups. "
                "Compare with your originals if available.",
            ),
            details=(
                TaskResultDetail(
                    key="trust_basis",
                    label="Verification",
                    value={
                        "matched_expected_head": "Matched the trusted full fingerprint",
                        "internally_consistent": "Signatures valid; newer updates may be missing",
                        "unauthenticated": "Restored without verifying authenticity",
                    }[result.trust_basis],
                ),
                *(
                    (
                        TaskResultDetail(
                            key="signing_key_verified",
                            label="Signing key",
                            value="Verified against the trusted full fingerprint",
                        ),
                    )
                    if result.signing_key_verified
                    else ()
                ),
            ),
        )

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    def _destination_safety_notes(self) -> tuple[str, ...]:
        if self.output_path is None:
            return ()
        issue = self._destination_issue()
        if issue is not None:
            return (issue.message,)
        return ("Recovered files require a new or empty folder. Existing files are not replaced.",)

    def _destination_issue(self) -> TaskIssue | None:
        if self.output_path is None:
            return None
        try:
            validate_recovery_directory(self.output_path)
        except (OSError, ValueError) as exc:
            return TaskIssue(
                code="RESTORE_DESTINATION_INVALID",
                message=str(exc),
                section="output",
            )
        return None

    def to_recovery_request(self) -> RecoveryRequest:
        return RecoveryRequest(
            config_path=self.config_path,
            frames=self.parsed_recovery_text(allow_unsigned=self.allow_unsigned).require_frames(),
            recovery_text_file=self.external_recovery_text_file,
            payloads_file=self.payloads_file,
            scan_paths=tuple(self.source_paths),
            **self.unlock_request_fields(),
            extension_index=self._recover_extension_index(),
            extension_doc_hash=self.extension_doc_hash,
            expected_head_doc_hash=self.expected_head_doc_hash,
            output_path=self.output_path,
            output_is_directory=True,
            allow_unsigned=self.allow_unsigned,
        )

    def _read_paths(self) -> tuple[Path, ...]:
        return self.content_read_paths(
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
            content_paths=(),
        )

    def _source_summary(self) -> str:
        request = self.source_assessment_request()
        if request is not None and request.source_kind == "recovery_inputs":
            return request.source_summary
        if self.source_paths:
            return format_count(len(self.source_paths), "scanned page")
        if self.recovery_text:
            return recovery_text_summary(self.recovery_text)
        if self.recovery_text_file is not None:
            return f"Recovery text: {display_path(self.recovery_text_file)}"
        if self.payloads_file is not None:
            return f"Backup payload file: {display_path(self.payloads_file)}"
        return "Load scanned pages, paste recovery text, or load a backup payload file."

    def _expected_head_summary(self) -> str:
        if self.expected_head_doc_hash is None:
            return "Not provided"
        return "Provided"

    def _target_summary(self) -> str:
        if self.target == "original":
            return "Initial backup only"
        if self.target == "specific_update":
            if self.extension_index is not None:
                return f"Update {self.extension_index}"
            if self.extension_doc_hash is not None:
                return "Version matching fingerprint"
            return "Specific version"
        return "Newest loaded version"

    def _authentication_summary(self) -> str:
        if self.allow_unsigned:
            return "Unsigned legacy backups allowed"
        return "Trusted signatures required"

    def _recover_extension_index(self) -> int | None:
        if self.target == "original":
            return 0
        if self.target == "specific_update":
            return self.extension_index
        return None

    def _execution_summary(self) -> str:
        output = str(self.output_path) if self.output_path is not None else "missing output"
        return f"Recover files into {output}"
