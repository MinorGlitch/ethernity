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

from pydantic import ConfigDict, StrictBool, model_validator

from ethernity.jobs.shared.issues import (
    JobIssue,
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
from ethernity.jobs.shared.recovery.source_assessment import (
    RecoveryJobRequest,
    SourceSelection,
)
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME


class RebuildRequest(RecoveryJobRequest):
    """Inputs to rebuild a backup from its latest recoverable state."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    backup_folder: Path | None = None
    output_dir: Path | None = None
    allow_stale_head: bool = False
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    qr_chunk_size: int | None = None
    allow_printed_passphrase: StrictBool = False

    @model_validator(mode="after")
    def _validate_qr_chunk_size(self) -> RebuildRequest:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        return self

    def issues(self) -> tuple[JobIssue, ...]:
        issues: list[JobIssue] = []
        if not self._has_exactly_one_source():
            issues.append(
                JobIssue(
                    code="REBUILD_SOURCE_REQUIRED",
                    message="Choose a backup folder or scanned pages.",
                    section="source",
                )
            )
        if not self.has_unlock_inputs:
            issues.append(
                JobIssue(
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
                JobIssue(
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
                JobIssue(
                    code="REBUILD_OUTPUT_REQUIRED",
                    message="Choose where rebuilt backup documents will be saved.",
                    section="output",
                )
            )
        issues.extend(self._advanced_issues())
        issues.extend(backup_destination_issues(self.output_dir))
        return self.source_assessment_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        if not self._has_exactly_one_source():
            return None
        if self.backup_folder is not None:
            return self.selected_source("backup_folder", folder=self.backup_folder)
        return self.selected_source("scanned_pages")

    def warnings(self) -> tuple[JobIssue, ...]:
        return (
            *stale_source_warnings(self.allow_stale_head, "REBUILD_STALE_SOURCE_ACCEPTED"),
            *qr_density_warnings(self.qr_chunk_size, "REBUILD_CUSTOM_QR_DENSITY"),
        )

    def _has_exactly_one_source(self) -> bool:
        return not (
            self.inputs.recovery_text or self.inputs.recovery_text_file or self.inputs.payloads_file
        ) and (self.backup_folder is not None) != bool(self.inputs.source_paths)

    def _advanced_issues(self) -> tuple[JobIssue, ...]:
        if self.inputs.auth_text_file is not None and self.inputs.auth_payloads_file is not None:
            return (
                JobIssue(
                    code="REBUILD_SIGNATURE_SOURCE_CONFLICT",
                    message="Choose either signature text or a signature payload, not both.",
                    section="advanced",
                ),
            )
        return ()
