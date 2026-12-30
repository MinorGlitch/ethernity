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

from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, PrivateAttr

from ethernity.jobs.shared.issues import TaskIssue, TaskValidationError
from ethernity.jobs.shared.outputs import validate_recovery_directory
from ethernity.jobs.shared.recovery.recovery_inputs import has_recovery_source, has_unlock_inputs
from ethernity.jobs.shared.recovery.service import (
    RestoreResult,
    execute_recover_plan,
    prepare_recover_plan,
)
from ethernity.jobs.shared.recovery.source_assessment import (
    ContentRecoveryTaskState,
    SourceSelection,
)
from ethernity.jobs.shared.requests import RecoveryRequest

RestoreTarget = Literal["latest", "original", "specific_update"]


class RestoreRequest(ContentRecoveryTaskState):
    """The source, version, unlock inputs and destination to restore."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    target: RestoreTarget = "latest"
    extension_index: int | None = None
    extension_doc_hash: str | None = None
    output_path: Path | None = None
    allow_unsigned: bool = False

    _default_folder: Path | None = PrivateAttr(default=None)

    def take_default_folder(self, folder: Path) -> None:
        """Restore to this folder, which nobody chose, unless the user chose another one."""

        if self.output_path in (None, self._default_folder):
            self._default_folder = self.output_path = folder

    def comparable_values(self) -> dict[str, object]:
        """The fields, without a folder that the user did not choose."""

        values = self.model_dump()
        if self.output_path == self._default_folder:
            values["output_path"] = None
        return values

    def issues(self) -> tuple[TaskIssue, ...]:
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
                    message="Enter a passphrase or load shards or exported recovery data.",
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
        return self.source_assessment_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection(allow_unsigned=self.allow_unsigned)

    def warnings(self) -> tuple[TaskIssue, ...]:
        if not self.allow_unsigned:
            return ()
        return (
            TaskIssue(
                code="RESTORE_UNSIGNED_ALLOWED",
                message="Unsigned backups are allowed. Their authenticity cannot be checked.",
                severity="warning",
                section="authentication",
            ),
        )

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

    def _recover_extension_index(self) -> int | None:
        if self.target == "original":
            return 0
        if self.target == "specific_update":
            return self.extension_index
        return None


def restore(request: RestoreRequest) -> RestoreResult:
    """Check all choices and restore the selected version into a new or empty folder."""

    request = request.validated_snapshot()
    for issue in request.issues():
        if issue.severity == "error":
            raise TaskValidationError(issue)

    session = request.recovery_session
    plan = prepare_recover_plan(request.to_recovery_request(), session=session)
    return execute_recover_plan(plan, session=session)


__all__ = ["RestoreRequest", "RestoreResult", "RestoreTarget", "restore"]
