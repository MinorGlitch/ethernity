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

from pydantic import ConfigDict, Field, model_validator

from ethernity.jobs.shared.issues import (
    JobIssue,
)
from ethernity.jobs.shared.page_layout import (
    BACKUP_RENDER_DOC_TYPES,
    ValidatedPaperSizeName,
    require_workflow_page_size,
)
from ethernity.jobs.shared.quorum import (
    OptionalSigningDocumentCount,
    RecoveryDocumentCount,
    validate_required_shard_count,
)
from ethernity.jobs.shared.recovery.source_assessment import ContentRecoveryJobRequest
from ethernity.jobs.shared.recovery_sheets import require_unused_sheet_folder
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME

SIGNING_KEY_RECOVERY_OFF_WARNING = (
    "No separate signing-key shards will be created. The replacement documents remain signed."
)


class ReplacementRecoveryRequest(ContentRecoveryJobRequest):
    """Inputs for replacing recovery sheets."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    output_dir: Path | None = None
    signing_key_recovery_payload_files: list[Path] = Field(default_factory=list)
    signing_key_recovery_documents: list[Path] = Field(default_factory=list)
    allow_stale_head: bool = False
    recovery_threshold: RecoveryDocumentCount = 2
    recovery_document_count: RecoveryDocumentCount = 3
    create_passphrase_recovery: bool = True
    create_signing_key_recovery: bool = False
    signing_key_recovery_threshold: OptionalSigningDocumentCount = None
    signing_key_recovery_count: OptionalSigningDocumentCount = None
    passphrase_replacement_count: int | None = None
    signing_key_replacement_count: int | None = None
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"

    extension_index: int | None = None
    extension_doc_hash: str | None = None

    @model_validator(mode="after")
    def _validate_recovery_document_counts(self) -> ReplacementRecoveryRequest:
        require_workflow_page_size(
            self.design,
            self.paper_size,
            candidate_doc_types=BACKUP_RENDER_DOC_TYPES,
        )
        if self.recovery_threshold < 1:
            raise ValueError("recovery document threshold must be at least 1")
        if self.recovery_document_count < self.recovery_threshold:
            raise ValueError("recovery document count must be at least the threshold")
        if self.passphrase_replacement_count is not None and self.passphrase_replacement_count < 1:
            raise ValueError("passphrase replacement count must be at least 1")
        if (
            self.signing_key_recovery_threshold is not None
            and self.signing_key_recovery_count is not None
            and self.signing_key_recovery_count < self.signing_key_recovery_threshold
        ):
            raise ValueError("signing key recovery document count must be at least the threshold")
        if (
            self.signing_key_replacement_count is not None
            and self.signing_key_replacement_count < 1
        ):
            raise ValueError("signing key replacement count must be at least 1")
        return self

    def set_recovery_quorum(self, threshold: int, count: int) -> None:
        """Apply an already validated quorum without an invalid intermediate assignment."""

        if threshold < 1 or count < threshold:
            raise ValueError("recovery quorum must use 1 <= required <= total")
        validate_required_shard_count(threshold, label="recovery document threshold")
        validate_required_shard_count(count, label="recovery document count")
        if count < self.recovery_threshold:
            self.recovery_threshold = threshold
            self.recovery_document_count = count
        else:
            self.recovery_document_count = count
            self.recovery_threshold = threshold

    @property
    def makes_signing_key_sheets(self) -> bool:
        return bool(
            self.create_signing_key_recovery
            or self.signing_key_replacement_count is not None
            or self.signing_key_recovery_threshold is not None
            or self.signing_key_recovery_count is not None
        )

    def set_signing_key_sheets(self, make: bool) -> None:
        """Make sheets for the signing key, as many as recovery sheets, or none."""

        self.signing_key_replacement_count = None
        self.signing_key_recovery_threshold = None
        self.signing_key_recovery_count = None
        self.create_signing_key_recovery = make

    def set_signing_key_quorum(self, needed: int, count: int) -> None:
        """Make another number of signing-key sheets than of recovery sheets."""

        # Without the old numbers no pair on the way can be wrong.
        self.set_signing_key_sheets(True)
        self.signing_key_recovery_threshold = min(needed, count)
        self.signing_key_recovery_count = count

    def issues(self) -> tuple[JobIssue, ...]:
        issues: list[JobIssue] = []
        if not self.inputs.has_source:
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_SOURCE_REQUIRED",
                    message="Choose backup documents.",
                    section="source",
                )
            )
        issues.extend(self.recovery_text_issues("REPLACE_RECOVERY_TEXT_INVALID"))
        if not self.has_unlock_inputs:
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_UNLOCK_REQUIRED",
                    message=(
                        "Enter a passphrase or load current shards or exported recovery data."
                    ),
                    section="unlock",
                )
            )
        if (
            self.inputs.source_paths
            and self.expected_head_doc_hash is None
            and not self.allow_stale_head
        ):
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_HEAD_TRUST_REQUIRED",
                    message=(
                        "Enter a separately saved fingerprint, or accept that "
                        "newer updates may be missing."
                    ),
                    section="freshness",
                )
            )
        issues.extend(self._output_issues())
        issues.extend(self.replacement_option_issues())
        return self.source_assessment_issues(issues)

    def _output_issues(self) -> tuple[JobIssue, ...]:
        if self.output_dir is None:
            return (
                JobIssue(
                    code="REPLACE_RECOVERY_OUTPUT_REQUIRED",
                    message="Choose where replacement shards will be saved.",
                    section="output",
                ),
            )
        try:
            require_unused_sheet_folder(self.output_dir)
        except ValueError as exc:
            return (
                JobIssue(
                    code="REPLACE_RECOVERY_OUTPUT_EXISTS",
                    message=str(exc),
                    section="output",
                ),
            )
        return ()

    def replacement_option_issues(self) -> list[JobIssue]:
        issues: list[JobIssue] = []
        if (
            self.signing_key_recovery_threshold is not None
            or self.signing_key_recovery_count is not None
        ) and (
            self.signing_key_recovery_threshold is None or self.signing_key_recovery_count is None
        ):
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_QUORUM_REQUIRED",
                    message="Set both required and total key-shard counts.",
                    section="signature",
                )
            )
        if not self.create_passphrase_recovery and not self.makes_signing_key_sheets:
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_DOCUMENT_TYPE_REQUIRED",
                    message="Choose at least one replacement shard type.",
                    section="recovery",
                )
            )
        if self.passphrase_replacement_count is not None and not self.create_passphrase_recovery:
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_DISABLED",
                    message="Choose passphrase recovery before setting a replacement count.",
                    section="recovery",
                )
            )
        if self.passphrase_replacement_count is not None and not (
            self.inputs.recovery_documents or self.inputs.recovery_payload_files
        ):
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_INPUT_REQUIRED",
                    message="Load the existing shards before replacing them.",
                    section="unlock",
                )
            )
        if (
            self.signing_key_replacement_count is not None
            and not self.signing_key_recovery_payload_files
            and not self.signing_key_recovery_documents
        ):
            issues.append(
                JobIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_REPLACEMENT_INPUT_REQUIRED",
                    message="Load exported signing-key data before replacing key shards.",
                    section="signature",
                )
            )
        return issues

    def warnings(self) -> tuple[JobIssue, ...]:
        warnings: list[JobIssue] = []
        warnings.extend(self._freshness_warnings())
        warnings.extend(self._recovery_warnings())
        if not self.makes_signing_key_sheets:
            warnings.append(
                JobIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF",
                    message=SIGNING_KEY_RECOVERY_OFF_WARNING,
                    severity="warning",
                    section="signature",
                )
            )
        return tuple(warnings)

    def signing_key_recovery_quorum(self) -> tuple[int, int]:
        return (
            self.signing_key_recovery_threshold or self.recovery_threshold,
            self.signing_key_recovery_count or self.recovery_document_count,
        )

    def _recovery_warnings(self) -> tuple[JobIssue, ...]:
        if self.recovery_threshold == 2 and self.recovery_document_count == 3:
            return ()
        return (
            JobIssue(
                code="REPLACE_RECOVERY_CUSTOM_QUORUM",
                message=f"Keep at least {self.recovery_threshold} of the "
                f"{self.recovery_document_count} shards.",
                severity="warning",
                section="recovery",
            ),
        )

    def _freshness_warnings(self) -> tuple[JobIssue, ...]:
        if not self.inputs.source_paths or not self.allow_stale_head:
            return ()
        return (
            JobIssue(
                code="REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED",
                message="These scans may not contain the latest backup version.",
                severity="warning",
                section="freshness",
            ),
        )
