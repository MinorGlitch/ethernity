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

"""Files, sources and print settings for an update to an existing backup."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ConfigDict, Field, PrivateAttr, field_validator, model_validator

from ethernity.config import load_cli_defaults, resolve_config_snapshot_path
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.errors import AddFilesIssue
from ethernity.jobs.shared import file_scan, issue_codes
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.issues import TaskIssue, qr_density_warnings, stale_source_warnings
from ethernity.jobs.shared.page_layout import ValidatedPaperSizeName, validate_backup_print_options
from ethernity.jobs.shared.recovery.recovery_inputs import has_recovery_source, has_unlock_inputs
from ethernity.jobs.shared.recovery.source_assessment import ContentRecoveryTaskState

if TYPE_CHECKING:
    from ethernity.jobs.add_files.service import AddFilesAssessment


def validate_recovery_sheet_counts(threshold: int, sheet_count: int) -> None:
    """Validate one passphrase recovery-sheet quorum."""

    if not 1 <= threshold <= MAX_SHARES:
        raise ValueError(f"recovery threshold must be between 1 and {MAX_SHARES}")
    if not 1 <= sheet_count <= MAX_SHARES:
        raise ValueError(f"shard count must be between 1 and {MAX_SHARES}")
    if threshold > sheet_count:
        raise ValueError("recovery threshold cannot exceed shard count")


@dataclass(frozen=True)
class _AssessmentCache:
    key: bytes
    assessment: AddFilesAssessment | None = None
    issue: TaskIssue | None = None
    prepared_key: bytes | None = None


class AddFilesRequest(ContentRecoveryTaskState):
    """Add files to an existing backup with a verified update."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    output_dir: Path | None = None
    input_paths: list[Path] = Field(default_factory=list)
    input_dirs: list[Path] = Field(default_factory=list)
    base_dir: Path | None = None
    # Without a base_dir the saved one is used. The desk shows None as "automatic" and turns it off.
    use_saved_base_dir: bool = True
    layout_debug_directory: Path | None = None
    allow_stale_head: bool = False
    update_mode: UpdateMode | None = None
    paper_size: ValidatedPaperSizeName | None = None
    design: str | None = None
    qr_chunk_size: int | None = None
    create_recovery_sheets: bool = False
    recovery_threshold: int = 2
    recovery_sheet_count: int = 3

    _assessment_cache: _AssessmentCache | None = PrivateAttr(default=None)
    # Which opened backup ``update_mode`` is for. None until the task was given one.
    _backup_number: int | None = PrivateAttr(default=None)

    @field_validator("expected_head_doc_hash")
    @classmethod
    def _normalize_expected_head(cls, value: str | None) -> str | None:
        if value is not None:
            normalized = value.strip().lower()
            if len(normalized) == 64 and all(c in "0123456789abcdef" for c in normalized):
                return normalized
        return value

    @model_validator(mode="after")
    def _validate_advanced_options(self) -> AddFilesRequest:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        validate_recovery_sheet_counts(self.recovery_threshold, self.recovery_sheet_count)
        return self

    def follow_backup(self, number: int) -> None:
        if self._backup_number not in (None, number):
            self.update_mode = None
        self._backup_number = number

    def follow_backup_of(self, state: AddFilesRequest) -> None:
        """Stay with the backup of the state that this one was made from."""

        self._backup_number = state._backup_number

    @property
    def new_files(self) -> tuple[Path, ...]:
        """The files and folders to add."""

        return (*self.input_paths, *self.input_dirs)

    @property
    def answered(self) -> bool:
        """Whether it is settled that the opened backup is the newest there is."""

        return self.allow_stale_head or self.expected_head_doc_hash is not None

    @property
    def new_sheets(self) -> SheetQuorum | None:
        if not self.create_recovery_sheets:
            return None
        return SheetQuorum(required=self.recovery_threshold, total=self.recovery_sheet_count)

    def add_new_files(self, paths: Iterable[Path]) -> TaskIssue | None:
        """Add files and folders. A folder takes over what is inside it. Looks at the disk."""

        marked = self.new_files
        for path in paths:
            marked = file_scan.add_mark(marked, path)
        return self._store_new_files(marked)

    def leave_out(self, paths: Iterable[Path]) -> TaskIssue | None:
        """Take files and folders away, also from inside an added folder. Looks at the disk."""

        marked = self.new_files
        try:
            for path in paths:
                marked = file_scan.remove_mark(marked, path)
        except (OSError, ValueError):
            return TaskIssue(
                code="ADD_FILES_FOLDER_UNREADABLE",
                message="The folder around it can't be opened. Remove the whole folder.",
                section="files",
            )
        return self._store_new_files(marked)

    def _store_new_files(self, marked: tuple[Path, ...]) -> TaskIssue | None:
        # One that is gone stays what it was.
        known = set(self.input_dirs)
        folders = {path for path in marked if path in known or os.path.isdir(path)}
        self.input_paths = [path for path in marked if path not in folders]
        self.input_dirs = [path for path in marked if path in folders]
        return None

    def issues(self) -> tuple[TaskIssue, ...]:
        issues = self._basic_issues()
        if not issues and (issue := self.assessment_issue) is not None:
            issues = (issue,)
        return self.source_assessment_issues(issues)

    def warnings(self) -> tuple[TaskIssue, ...]:
        return (
            *stale_source_warnings(self.allow_stale_head, "ADD_FILES_STALE_SOURCE_ACCEPTED"),
            *qr_density_warnings(self.qr_chunk_size, "ADD_FILES_CUSTOM_QR_DENSITY"),
        )

    def resolved_base_dir(self) -> Path | None:
        if self.base_dir is not None or not self.use_saved_base_dir:
            return self.base_dir
        saved = load_cli_defaults(self.config_path).add_files.base_dir
        return Path(saved) if saved is not None else None

    def with_resolved_base_dir(self) -> AddFilesRequest:
        """Settle saved path defaults before inspecting the selected files."""

        if self.base_dir is not None or not self.use_saved_base_dir:
            return self
        return self.model_copy(
            update={"base_dir": self.resolved_base_dir(), "use_saved_base_dir": False}
        )

    def _basic_issues(self) -> tuple[TaskIssue, ...]:
        issues: list[TaskIssue] = []
        has_source = has_recovery_source(self)
        if not has_source:
            issues.append(
                TaskIssue(
                    code="ADD_FILES_SOURCE_REQUIRED",
                    message="Load backup documents, paste printed text, or load exported data.",
                    section="source",
                )
            )
        if self.recovery_text and self.parsed_recovery_text().error is not None:
            issues.append(
                TaskIssue(
                    code="ADD_FILES_RECOVERY_TEXT_INVALID",
                    message="Could not read the pasted text. Copy the full MAIN and AUTH blocks.",
                    section="source",
                )
            )
        if self.auth_text_file is not None and self.auth_payloads_file is not None:
            issues.append(
                TaskIssue(
                    code="ADD_FILES_SIGNATURE_SOURCE_CONFLICT",
                    message="Choose either signature text or a signature payload, not both.",
                    section="advanced",
                )
            )
        if not self.new_files:
            issues.append(
                TaskIssue(
                    code=issue_codes.ADD_FILES_INPUT_REQUIRED,
                    message="Choose at least one file or folder to add.",
                    section="files",
                )
            )
        if not has_unlock_inputs(self):
            issues.append(
                TaskIssue(
                    code="ADD_FILES_UNLOCK_REQUIRED",
                    message="Enter a passphrase or load shards or exported recovery data.",
                    section="unlock",
                )
            )
        if has_source and not self.answered:
            issues.append(
                TaskIssue(
                    code="ADD_FILES_HEAD_TRUST_REQUIRED",
                    message=(
                        "Enter the expected latest fingerprint, or accept the newest loaded "
                        "version."
                    ),
                    section="freshness",
                )
            )
        return tuple(issues)

    def resolved_output_dir(self) -> Path | None:
        """Return the custom destination or the automatic destination approved in review."""

        if self.output_dir is not None:
            return self.output_dir
        assessment = self.assessment
        return assessment.request.output_dir if assessment is not None else None

    @property
    def assessment(self) -> AddFilesAssessment | None:
        cache = self._current_review()
        return cache.assessment if cache else None

    @property
    def assessment_issue(self) -> TaskIssue | None:
        cache = self._current_review()
        return cache.issue if cache else None

    @property
    def has_review(self) -> bool:
        """A previous review, even if its settings have since changed."""

        return self._assessment_cache is not None

    def clear_review(self) -> None:
        self._assessment_cache = None

    def store_review(self, key: bytes, assessment: AddFilesAssessment) -> None:
        if not assessment.ready:
            issue = (
                assessment.issues[0]
                if assessment.issues
                else AddFilesIssue(
                    code=issue_codes.RUNTIME_ERROR,
                    message="Add Files must pass assessment before execution.",
                )
            )
            self._assessment_cache = _AssessmentCache(
                key=key,
                issue=TaskIssue(
                    code=issue.code,
                    message=issue.message,
                    section=_assessment_issue_section(issue),
                ),
            )
            return
        self._assessment_cache = _AssessmentCache(
            key=key, assessment=assessment, prepared_key=assessment.prepared_key()
        )

    def assessment_key(self) -> bytes:
        state_payload = self.model_dump_json(exclude={"config_path"}).encode("utf-8")
        try:
            config_payload = resolve_config_snapshot_path(self.config_path).read_bytes()
        except OSError as exc:
            config_payload = f"{type(exc).__name__}:{exc}".encode()
        config_version = hashlib.sha256(config_payload).hexdigest()
        return hashlib.sha256(state_payload + b"\0" + config_version.encode()).digest()

    def _current_review(self) -> _AssessmentCache | None:
        cache = self._assessment_cache
        if cache is None or cache.key != self.assessment_key():
            return None
        if cache.assessment and cache.prepared_key != cache.assessment.prepared_key():
            return None
        return cache

    def resolved_update_mode(self) -> UpdateMode | None:
        assessment = self.assessment
        assessed = assessment.assessed if assessment else None
        if assessed is not None:
            return assessed.prepared.plan.update_mode
        source = self.current_source_assessment()
        if source is not None and source.has_updates:
            return None
        return self.update_mode or UpdateMode.CUMULATIVE


def _assessment_issue_section(issue: AddFilesIssue) -> str:
    code = issue.code
    if code in {
        "DELETE_NOT_SUPPORTED",
        issue_codes.ADD_FILES_INPUT_REQUIRED,
        issue_codes.ADD_FILES_NO_CHANGES,
        issue_codes.ADD_FILES_NOT_REBUILDABLE,
        issue_codes.EXTENSION_TOO_LARGE,
        issue_codes.ADD_FILES_RECOVERY_OUTPUT_EXISTS,
    }:
        return "advanced" if code == issue_codes.ADD_FILES_RECOVERY_OUTPUT_EXISTS else "files"
    if code in {issue_codes.EXTENSION_PUBLISH_TARGET_INVALID, issue_codes.OUTPUT_REQUIRED}:
        return "output"
    if code == "ADD_FILES_HEAD_TRUST_REQUIRED":
        return "freshness"
    if code == issue_codes.RECOVERY_HEAD_UNTRUSTED and (
        "expected_head_doc_hash" in issue.details or "freshness_scope" in issue.details
    ):
        return "freshness"
    return "source"
