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

from pydantic import ConfigDict, PrivateAttr, model_validator

from ethernity.jobs.shared.issues import (
    TaskIssue,
    qr_density_warnings,
    stale_source_warnings,
)
from ethernity.jobs.shared.output_checks import (
    backup_destination_issues,
)
from ethernity.jobs.shared.page_layout import (
    ValidatedPaperSizeName,
    validate_backup_print_options,
)
from ethernity.jobs.shared.recovery.recovery_inputs import has_unlock_inputs
from ethernity.jobs.shared.recovery.source_assessment import (
    RecoveryTaskState,
    SourceSelection,
    folder_or_scans_source_selection,
)
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME


class RebuildRequest(RecoveryTaskState):
    """Inputs to rebuild a backup from its latest recoverable state."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    backup_folder: Path | None = None
    output_dir: Path | None = None
    allow_stale_head: bool = False
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    qr_chunk_size: int | None = None
    layout_debug_dir: Path | None = None
    # The newest version for which the user agreed to a guide with the passphrase in it.
    _agreed_for: str | None = PrivateAttr(default=None)

    def agree_to_print_passphrase(self, fingerprint: str | None) -> None:
        """The user knows that the new guide alone opens the backup. Another backup asks again."""

        self._agreed_for = fingerprint

    def may_print_passphrase(self, fingerprint: str | None) -> bool:
        return fingerprint is not None and self._agreed_for == fingerprint

    @model_validator(mode="after")
    def _validate_qr_chunk_size(self) -> RebuildRequest:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        return self

    def issues(self) -> tuple[TaskIssue, ...]:
        issues: list[TaskIssue] = []
        if not self._has_exactly_one_source():
            issues.append(
                TaskIssue(
                    code="REBUILD_SOURCE_REQUIRED",
                    message="Choose a backup folder or scanned pages.",
                    section="source",
                )
            )
        if not has_unlock_inputs(self):
            issues.append(
                TaskIssue(
                    code="REBUILD_UNLOCK_REQUIRED",
                    message="Enter a passphrase or load shards or exported recovery data.",
                    section="unlock",
                )
            )
        if (
            self._has_exactly_one_source()
            and self.expected_head_doc_hash is None
            and not self.allow_stale_head
        ):
            issues.append(
                TaskIssue(
                    code="REBUILD_HEAD_TRUST_REQUIRED",
                    message=(
                        "Enter the expected latest fingerprint, or accept the newest loaded "
                        "version."
                    ),
                    section="freshness",
                )
            )
        if self.output_dir is None:
            issues.append(
                TaskIssue(
                    code="REBUILD_OUTPUT_REQUIRED",
                    message="Choose where rebuilt backup documents will be saved.",
                    section="output",
                )
            )
        issues.extend(self._advanced_issues())
        issues.extend(backup_destination_issues(self.output_dir))
        return self.source_assessment_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        return folder_or_scans_source_selection(
            session=self.recovery_session,
            backup_folder=self.backup_folder,
            scan_paths=self.source_paths,
            config_path=self.config_path,
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
        )

    def warnings(self) -> tuple[TaskIssue, ...]:
        return (
            *stale_source_warnings(self.allow_stale_head, "REBUILD_STALE_SOURCE_ACCEPTED"),
            *qr_density_warnings(self.qr_chunk_size, "REBUILD_CUSTOM_QR_DENSITY"),
        )

    def _has_exactly_one_source(self) -> bool:
        return (self.backup_folder is not None) != bool(self.source_paths)

    def _advanced_issues(self) -> tuple[TaskIssue, ...]:
        if self.auth_text_file is not None and self.auth_payloads_file is not None:
            return (
                TaskIssue(
                    code="REBUILD_SIGNATURE_SOURCE_CONFLICT",
                    message="Choose either signature text or a signature payload, not both.",
                    section="advanced",
                ),
            )
        return ()
