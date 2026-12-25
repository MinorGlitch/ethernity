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

import hashlib
import os
import secrets
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from pydantic import ConfigDict, Field, PrivateAttr, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.config import load_cli_defaults, resolve_config_snapshot_path
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.framing import DOC_ID_LEN
from ethernity.extensions.staging import StagedExtensionPaths, extension_output_directory_name
from ethernity.formats.extension_mode import UpdateMode
from ethernity.page_sizes import paper_size_names, resolve_paper_size
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from ethernity.tasks import file_scan
from ethernity.tasks.backup_estimate import BackupEstimate
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.backup_files import check_pages
from ethernity.tasks.backup_inputs import has_selected_inputs
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.common_sections import (
    advanced_section,
    confirmed_source_section,
    qr_density_warnings,
    stale_source_warnings,
    unlock_section,
)
from ethernity.tasks.file_summary import (
    display_path,
    format_count,
    selected_paths_summary,
)
from ethernity.tasks.models import (
    CreatedDocument,
    DocumentKind,
    PreviewItem,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskResultDetail,
    TaskSection,
    TaskSectionStatus,
    TaskValidation,
)
from ethernity.tasks.open_backup import (
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.tasks.output_checks import check_save_folder
from ethernity.tasks.page_layout import (
    ValidatedPaperSizeName,
    validate_backup_print_options,
)
from ethernity.tasks.page_plan import (
    DocumentPages,
    DocumentRow,
    PagePlan,
    PagePlanRequest,
    PagesDoNotFit,
    document_rows,
    plan_backup_pages,
)
from ethernity.tasks.presentation.recovery import (
    signature_source_summary,
    unlock_input_summary,
)
from ethernity.tasks.qr_density import density_steps, saved_density
from ethernity.tasks.readiness import Readiness, WayOut, cannot_save
from ethernity.tasks.recovery_inputs import (
    has_recovery_source,
    has_unlock_inputs,
)
from ethernity.tasks.restore import restore_choices
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.source_assessment import (
    ContentRecoveryTaskState,
    SourceAssessmentRequest,
    SourceSelection,
)
from ethernity.workflows.add_files.capacity import require_rebuildable_result
from ethernity.workflows.add_files.errors import AddFilesWorkflowError
from ethernity.workflows.add_files.main_document_rendering import build_main_qr_payloads
from ethernity.workflows.add_files.models import ExtensionPublication
from ethernity.workflows.add_files.output_settings import resolve_add_files_output_settings
from ethernity.workflows.add_files.prepare import (
    encrypt_prepared_extension_document,
    prepare_add_files_run,
)
from ethernity.workflows.add_files.recovery_rendering import build_recovery_inputs
from ethernity.workflows.add_files.request import (
    AddFilesRequest,
    validate_recovery_sheet_counts,
)
from ethernity.workflows.add_files.service import (
    AddFilesAssessment,
    AddFilesIssue,
    assess_add_files,
    execute_add_files,
)
from ethernity.workflows.shared import issue_codes

# Makes a key useless outside this process, so it can't be used to try passphrases.
_KEY_SECRET = secrets.token_bytes(32)

_MODES = (UpdateMode.CUMULATIVE, UpdateMode.INCREMENTAL)
_MODE_WORDS = {
    UpdateMode.CUMULATIVE: "all changes",
    UpdateMode.INCREMENTAL: "only what is new",
}


@dataclass(frozen=True)
class _AssessmentCache:
    key: bytes
    assessment: AddFilesAssessment | None = None
    issue: TaskIssue | None = None


class AddFilesTaskState(ContentRecoveryTaskState):
    """Beginner-facing state for adding files to an existing backup."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    output_dir: Path | None = None
    input_paths: list[Path] = Field(default_factory=list)
    input_dirs: list[Path] = Field(default_factory=list)
    base_dir: Path | None = None
    # Without a base_dir the saved one is used. The desk shows None as "automatic" and turns it off.
    use_saved_base_dir: bool = True
    recovery_documents: list[Path] = Field(default_factory=list)
    recovery_payload_files: list[Path] = Field(default_factory=list)
    expected_head_doc_hash: str | None = None
    allow_stale_head: bool = False
    update_mode: UpdateMode | None = None
    paper_size: ValidatedPaperSizeName | None = None
    design: str | None = None
    qr_chunk_size: int | None = None
    create_recovery_sheets: bool = False
    recovery_threshold: int = 2
    recovery_sheet_count: int = 3

    _assessment_cache: _AssessmentCache | None = PrivateAttr(default=None)
    _presentation_assessment_key: bytes | None = PrivateAttr(default=None)

    @contextmanager
    def presentation_snapshot(
        self, request: SourceAssessmentRequest | None = None
    ) -> Iterator[None]:
        previous_key = self._presentation_assessment_key
        with super().presentation_snapshot(request):
            if self._assessment_cache is not None:
                self._presentation_assessment_key = self._assessment_key()
            try:
                yield
            finally:
                self._presentation_assessment_key = previous_key

    @model_validator(mode="after")
    def _validate_advanced_options(self) -> AddFilesTaskState:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        validate_recovery_sheet_counts(self.recovery_threshold, self.recovery_sheet_count)
        return self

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

    def sheet_choices(self) -> tuple[ChoiceRow, ...]:
        """How many new recovery sheets to make. None is usual, as the old ones still work."""

        sheets, needed = self._sheet_steps(), self._needed_steps()
        rows = [
            ChoiceRow(
                key="sheets",
                label="Sheets",
                value=str(sheets.current or "none"),
                changed=sheets.current != 0,
                can_go_down=sheets.can_go(-1),
                can_go_up=sheets.can_go(1),
            )
        ]
        if self.create_recovery_sheets:
            rows.append(
                ChoiceRow(
                    key="needed",
                    label="Needed",
                    value=str(needed.current),
                    changed=False,
                    can_go_down=needed.can_go(-1),
                    can_go_up=needed.can_go(1),
                )
            )
        return tuple(rows)

    def sheet_words(self) -> str:
        sheets = self.new_sheets
        if sheets is None:
            return "Your old sheets open it too."
        if sheets.total == 1:
            return "The new sheet opens it. So do your old sheets."
        some = "All" if sheets.required == sheets.total else f"Any {sheets.required} of the"
        return f"{some} {sheets.total} new sheets open it. So do your old sheets."

    def _sheet_steps(self) -> ChoiceSteps:
        if not self.create_recovery_sheets:
            # The first step gives the number that is usual, or the one that was chosen before.
            return ChoiceSteps((0, self.recovery_sheet_count), 0, self._set_sheets)
        return ChoiceSteps(range(MAX_SHARES + 1), self.recovery_sheet_count, self._set_sheets)

    def _set_sheets(self, count: int) -> None:
        self.create_recovery_sheets = count > 0
        if count:
            # In this order the number that is needed is never larger than how many there are.
            self.recovery_threshold = min(self.recovery_threshold, count)
            self.recovery_sheet_count = count

    def _needed_steps(self) -> ChoiceSteps:
        def store(count: int) -> None:
            self.recovery_threshold = count

        values = range(1, self.recovery_sheet_count + 1) if self.create_recovery_sheets else ()
        return ChoiceSteps(values, self.recovery_threshold, store)

    def sections(self) -> tuple[TaskSection, ...]:
        output_dir = self.resolved_output_dir()
        sections = (
            TaskSection(
                key="source",
                title="Current backup",
                status=self._source_status(),
                summary=self._source_summary(),
                action_label="Choose backup source...",
            ),
            TaskSection(
                key="files",
                title="Files to add or replace",
                status=(
                    "ready" if has_selected_inputs(self.input_paths, self.input_dirs) else "missing"
                ),
                summary=self._input_summary(),
                action_label="Choose files...",
            ),
            unlock_section(self, "Unlock backup"),
            confirmed_source_section(
                self.expected_head_doc_hash, self.allow_stale_head, self._freshness_summary()
            ),
            TaskSection(
                key="output",
                title="Save update to",
                status="ready",
                summary=display_path(output_dir)
                if output_dir is not None
                else "Automatic folder in the current directory",
                action_label="Choose output folder...",
            ),
            advanced_section((), self._advanced_warnings(), self._advanced_summary()),
        )
        cache = self._current_assessment_cache()
        if cache is None or cache.issue is None:
            return sections
        issue_section = cache.issue.section or "source"
        return tuple(
            section.model_copy(
                update={
                    "status": "blocked",
                    "detail": cache.issue.message,
                }
            )
            if section.key == issue_section
            else section
            for section in sections
        )

    def validate_task(self) -> TaskValidation:
        issues = list(self._basic_issues())
        cache = self._current_assessment_cache()
        if not issues and cache is not None and cache.issue is not None:
            issues.append(cache.issue)
        return self.validation_with_source_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection(
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
        )

    def prepare_review(self, *, force: bool = False) -> None:
        """Prime one execution-grade assessment for preview, review, and execution."""

        if not force and self._current_assessment_cache() is not None:
            return
        basic_issues = self._basic_issues()
        if basic_issues:
            self._assessment_cache = None
            return
        key = self._assessment_key()
        assessment = assess_add_files(self.to_add_files_request(), session=self.recovery_session)
        if assessment.issues:
            issue = assessment.issues[0]
            self._assessment_cache = _AssessmentCache(
                key=key,
                issue=TaskIssue(
                    code=issue.code,
                    message=issue.message,
                    section=_assessment_issue_section(issue),
                ),
            )
            return
        self._assessment_cache = _AssessmentCache(key=key, assessment=assessment)

    def _basic_issues(self) -> tuple[TaskIssue, ...]:
        issues: list[TaskIssue] = []
        if not has_recovery_source(self):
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
        if not has_selected_inputs(self.input_paths, self.input_dirs):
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
                    message="Enter a passphrase or load recovery sheets or exported recovery data.",
                    section="unlock",
                )
            )
        if (
            has_recovery_source(self)
            and self.expected_head_doc_hash is None
            and not self.allow_stale_head
        ):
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
        cache = self._current_assessment_cache()
        assessment = cache.assessment if cache is not None else None
        if assessment is not None and assessment.request.output_dir is not None:
            return Path(assessment.request.output_dir)
        return None

    def preview(self) -> TaskPreview:
        output_dir = self.resolved_output_dir()
        cache = self._current_assessment_cache()
        assessment = cache.assessment if cache is not None else None
        assessed = assessment.assessed if assessment is not None else None
        warnings = (*self._freshness_warnings(), *self._advanced_warnings())
        items = [
            PreviewItem(label="Backup source", detail=self._source_summary()),
            PreviewItem(label="Files", detail=self._input_summary()),
            PreviewItem(label="Unlock", detail=unlock_input_summary(self)),
            PreviewItem(
                label="Destination",
                detail=display_path(output_dir)
                if output_dir is not None
                else "Automatic folder named for the original backup and update number",
            ),
            PreviewItem(label="Backup version", detail=self._freshness_summary()),
            PreviewItem(
                label="Verification source",
                detail=signature_source_summary(self.auth_text_file, self.auth_payloads_file),
            ),
            PreviewItem(label="Recovery sheets", detail=self.recovery_sheet_summary()),
            PreviewItem(label="Update mode", detail=self.update_mode_summary()),
            PreviewItem(
                label="New documents",
                detail="Backup update and recovery guide",
            ),
        ]
        if assessed is not None:
            assert assessment is not None
            prepared = assessed.prepared
            encrypted = assessed.encrypted
            stats = encrypted.built.stats
            items.extend(
                (
                    PreviewItem(label="Next update", detail=f"{prepared.next_index:02d}"),
                    PreviewItem(
                        label="Recovery chain",
                        detail=self._chain_recovery_guidance(prepared.next_index),
                    ),
                    PreviewItem(
                        label="File changes",
                        detail=(
                            f"{len(prepared.changed_paths)} changed, "
                            f"{len(prepared.new_paths)} new, "
                            f"{len(prepared.unchanged_paths)} unchanged"
                        ),
                    ),
                    PreviewItem(
                        label="Chunk reuse",
                        detail=f"{stats.new_chunks} new, {stats.reused_chunks} reused",
                    ),
                    PreviewItem(
                        label="Parent fingerprint",
                        detail=prepared.parent_doc_hash.hex(),
                    ),
                    PreviewItem(label="New fingerprint", detail=encrypted.doc_hash.hex()),
                    PreviewItem(
                        label="Update folder",
                        detail=str(output_dir),
                    ),
                    PreviewItem(
                        label="Print layout",
                        detail=(
                            f"{assessed.output_settings.config.paper_size}, "
                            f"{assessed.output_settings.config.design_name}, "
                            f"{assessed.output_settings.qr_chunk_size} bytes per QR"
                        ),
                    ),
                )
            )
            recovery_output = assessment.recovery_sheet_output_dir
            if recovery_output is not None:
                items.append(
                    PreviewItem(
                        label="Recovery sheet folder",
                        detail=str(recovery_output),
                    )
                )
        if self.qr_chunk_size is not None:
            items.append(PreviewItem(label="QR density", detail=f"{self.qr_chunk_size} bytes"))
        return TaskPreview(
            title="Backup update to create",
            items=tuple(items),
            warnings=warnings,
        )

    def execution_plan(self) -> TaskExecutionPlan:
        output_folder = self.resolved_output_dir()
        cache = self._current_assessment_cache()
        assessment = cache.assessment if cache is not None else None
        assessed = assessment.assessed if assessment is not None else None
        recovery_output = self._recovery_sheet_output_path(assessment)
        outputs = tuple(path for path in (output_folder, recovery_output) if path is not None)
        summary = (
            f"Create backup update {assessed.prepared.next_index:02d} in {output_folder}"
            if assessed is not None
            else f"Add files to {output_folder or 'an automatic update folder'}"
        )
        return TaskExecutionPlan(
            summary=summary,
            read_paths=self._read_paths(),
            output_paths=outputs,
            writes_files=True,
            safety_notes=(
                "New update documents are written to the selected output folder.",
                "Matching paths are replaced. Other paths are not deleted or renamed.",
            ),
            trust_notes=(
                f"Backup version: {self._freshness_summary()}",
                "Latest means the newest valid version in the documents you loaded.",
            ),
            recovery_notes=(
                f"Unlock: {unlock_input_summary(self)}",
                self._chain_recovery_guidance(
                    assessed.prepared.next_index if assessed is not None else None
                ),
                self._recovery_plan_note(),
            ),
        )

    def execute(self) -> TaskExecutionResult:
        if self._current_assessment_cache() is None:
            self.prepare_review()
        validation = self.validate_task()
        validation.require_ready("The update is not ready.")

        cache = self._current_assessment_cache()
        if cache is None or cache.assessment is None:
            raise ValueError("The update could not be prepared for review.")
        execution = execute_add_files(
            cache.assessment,
            config_path=str(self.config_path) if self.config_path is not None else None,
        )
        if not execution.ok or execution.executed is None:
            issue = execution.issues[0]
            raise AddFilesWorkflowError(
                code=issue.code, message=issue.message, details=issue.details
            )
        executed = execution.executed
        result = executed.result
        output_paths = (
            result.qr_document_path,
            result.recovery_document_path,
        )
        prepared = executed.prepared
        encrypted = executed.publish.encrypted
        stats = encrypted.built.stats
        details = (
            TaskResultDetail(
                key="update_mode",
                label="Update mode",
                value=prepared.plan.update_mode.value,
            ),
            TaskResultDetail(key="index", label="Update index", value=result.index),
            TaskResultDetail(key="doc_id", label="Document ID", value=result.doc_id.hex()),
            TaskResultDetail(
                key="doc_hash",
                label="New full fingerprint",
                value=result.doc_hash.hex(),
            ),
            TaskResultDetail(
                key="parent_head_index",
                label="Parent update index",
                value=result.parent_head_index,
            ),
            TaskResultDetail(
                key="parent_head_doc_hash",
                label="Parent full fingerprint",
                value=prepared.parent_doc_hash.hex(),
            ),
            TaskResultDetail(
                key="output_dir",
                label="Update output folder",
                value=str(result.final_dir),
            ),
            TaskResultDetail(
                key="changed_path_count",
                label="Changed paths",
                value=len(prepared.changed_paths),
            ),
            TaskResultDetail(
                key="new_path_count",
                label="New paths",
                value=len(prepared.new_paths),
            ),
            TaskResultDetail(
                key="unchanged_path_count",
                label="Unchanged selected paths",
                value=len(prepared.unchanged_paths),
            ),
            TaskResultDetail(
                key="file_bytes",
                label="Included file bytes",
                value=stats.file_bytes,
            ),
            TaskResultDetail(key="new_chunks", label="New chunks", value=stats.new_chunks),
            TaskResultDetail(
                key="reused_chunks",
                label="Reused chunks",
                value=stats.reused_chunks,
            ),
            TaskResultDetail(
                key="extension_plaintext_bytes",
                label="Update payload bytes",
                value=len(encrypted.plaintext),
            ),
            TaskResultDetail(
                key="extension_ciphertext_bytes",
                label="Encrypted update bytes",
                value=len(encrypted.ciphertext),
            ),
        )
        next_steps = (
            self._chain_recovery_guidance(result.index),
            "Use Rebuild to combine the backup and updates into a new set of documents.",
            "Save the new fingerprint as the expected latest version before the next update.",
            "Print every new PDF at 100% (actual size).",
            "Test recovery from scans of the new pages with the reusable recovery kit.",
        )
        recovery_sheets = execution.recovery_sheets
        if recovery_sheets.status == "failed":
            return TaskExecutionResult(
                status="partially_succeeded",
                message=(
                    f"Added files as backup update {result.index:02d}, but recovery sheets "
                    "were not created."
                ),
                output_paths=output_paths,
                recovery_check_paths=(result.qr_document_path,),
                documents=_saved_documents(output_paths),
                details=(
                    *details,
                    TaskResultDetail(
                        key="recovery_sheets",
                        label="Recovery sheets",
                        value=f"Not created: {recovery_sheets.error}",
                    ),
                ),
                next_steps=(
                    (
                        "The update is saved. Use Replace sheets with its new fingerprint "
                        "to create the missing sheets. Do not repeat Add files."
                    ),
                    *next_steps,
                ),
            )
        if recovery_sheets.status == "created":
            output_paths = (*output_paths, *recovery_sheets.paths)
            details = (
                *details,
                TaskResultDetail(
                    key="recovery_sheets",
                    label="Recovery sheets",
                    value=(
                        f"{self.recovery_sheet_count} created; "
                        f"{self.recovery_threshold} needed to restore"
                    ),
                ),
            )
            next_steps = (
                "Keep the new recovery sheets separate from the backup and from one another.",
                *next_steps,
            )
        return TaskExecutionResult(
            status="succeeded",
            message=f"Added files as backup update {result.index:02d}.",
            output_paths=output_paths,
            recovery_check_paths=(
                result.qr_document_path,
                *(recovery_sheets.paths if recovery_sheets.status == "created" else ()),
            ),
            details=details,
            next_steps=next_steps,
            documents=_saved_documents(output_paths),
        )

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    def to_add_files_request(self) -> AddFilesRequest:
        base_dir = self.base_dir
        if base_dir is None and self.use_saved_base_dir:
            defaults = load_cli_defaults(self.config_path).add_files
            base_dir = Path(defaults.base_dir) if defaults.base_dir is not None else None
        return AddFilesRequest(
            config_path=str(self.config_path) if self.config_path is not None else None,
            scan_paths=tuple(str(path) for path in self.source_paths),
            recovery_text_file=str(self.recovery_text_file)
            if self.recovery_text_file is not None
            else None,
            payloads_file=str(self.payloads_file) if self.payloads_file is not None else None,
            frames=self.parsed_recovery_text().require_frames(),
            auth_text_file=str(self.auth_text_file) if self.auth_text_file is not None else None,
            auth_payloads_file=str(self.auth_payloads_file)
            if self.auth_payloads_file is not None
            else None,
            output_dir=str(self.output_dir) if self.output_dir is not None else None,
            input_paths=tuple(str(path) for path in self.input_paths),
            input_directories=tuple(str(path) for path in self.input_dirs),
            base_directory=str(base_dir) if base_dir is not None else None,
            passphrase=self.passphrase,
            shard_scan_paths=tuple(str(path) for path in self.recovery_documents),
            shard_payload_files=tuple(str(path) for path in self.recovery_payload_files),
            expected_head_doc_hash=self.expected_head_doc_hash,
            allow_stale_head=self.allow_stale_head,
            update_mode=self.update_mode,
            create_recovery_sheets=self.create_recovery_sheets,
            recovery_threshold=self.recovery_threshold,
            recovery_sheet_count=self.recovery_sheet_count,
            paper_size=self.paper_size,
            design=self.design,
            qr_chunk_size=self.qr_chunk_size,
        )

    def _assessment_key(self) -> bytes:
        if self._presentation_assessment_key is not None:
            return self._presentation_assessment_key
        state_payload = self.model_dump_json(exclude={"config_path"}).encode("utf-8")
        request = self._presentation_request[0] if self._presentation_request else None
        if request is not None:
            config_version = request.config_version
        else:
            try:
                config_payload = resolve_config_snapshot_path(self.config_path).read_bytes()
            except OSError as exc:
                config_payload = f"{type(exc).__name__}:{exc}".encode()
            config_version = hashlib.sha256(config_payload).hexdigest()
        return hashlib.sha256(state_payload + b"\0" + config_version.encode()).digest()

    def _current_assessment_cache(self) -> _AssessmentCache | None:
        cache = self._assessment_cache
        if cache is None:
            return None
        return cache if cache.key == self._assessment_key() else None

    def _source_status(self) -> TaskSectionStatus:
        return "ready" if has_recovery_source(self) else "missing"

    def _source_summary(self) -> str:
        request = self.source_assessment_request()
        if request is not None:
            return request.source_summary
        return "Choose backup documents, printed text, or exported data."

    def _read_paths(self) -> tuple[Path, ...]:
        return self.content_read_paths(
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
            content_paths=(*self.input_paths, *self.input_dirs),
        )

    def _freshness_summary(self) -> str:
        if self.expected_head_doc_hash is not None:
            return "Latest fingerprint provided"
        if self.allow_stale_head:
            return "Newest loaded version accepted"
        return "Confirm the loaded documents contain the latest version"

    def _freshness_warnings(self) -> tuple[TaskIssue, ...]:
        return stale_source_warnings(self.allow_stale_head, "ADD_FILES_STALE_SOURCE_ACCEPTED")

    def _input_summary(self) -> str:
        base_dir = self.base_dir
        cache = self._current_assessment_cache()
        assessment = cache.assessment if cache is not None else None
        if (
            base_dir is None
            and assessment is not None
            and assessment.assessed is not None
            and assessment.assessed.prepared.request.base_directory is not None
        ):
            base_dir = Path(assessment.assessed.prepared.request.base_directory)
        return selected_paths_summary(
            input_paths=self.input_paths,
            input_dirs=self.input_dirs,
            base_dir=base_dir,
            empty_label="No files selected.",
        )

    def _advanced_summary(self) -> str:
        cache = self._current_assessment_cache()
        assessment = cache.assessment if cache is not None else None
        assessed = assessment.assessed if assessment is not None else None
        if assessed is not None:
            return ", ".join(
                (
                    self.recovery_sheet_summary(),
                    f"{assessed.output_settings.config.paper_size} "
                    f"{assessed.output_settings.config.design_name}",
                )
            )
        parts = [self.recovery_sheet_summary()]
        if self.base_dir is not None:
            parts.append(f"base {display_path(self.base_dir)}")
        if self.qr_chunk_size is not None:
            parts.append(f"QR {self.qr_chunk_size} bytes")
        return ", ".join(parts)

    def _advanced_warnings(self) -> tuple[TaskIssue, ...]:
        return qr_density_warnings(self.qr_chunk_size, "ADD_FILES_CUSTOM_QR_DENSITY")

    def recovery_sheet_summary(self) -> str:
        if not self.create_recovery_sheets:
            return "No new recovery sheets"
        return (
            f"{self.recovery_sheet_count} new recovery sheets, "
            f"{self.recovery_threshold} needed to restore"
        )

    def _recovery_plan_note(self) -> str:
        inherited = "The update uses the same passphrase and signing key."
        if not self.create_recovery_sheets:
            return f"{inherited} No new recovery sheets will be created."
        return (
            f"{inherited} After saving the update, create "
            f"{self.recovery_sheet_count} recovery sheets for it."
        )

    def resolved_update_mode(self) -> UpdateMode | None:
        cache = self._current_assessment_cache()
        assessed = cache.assessment.assessed if cache and cache.assessment else None
        if assessed is not None:
            return assessed.prepared.plan.update_mode
        source = self.current_source_assessment()
        if source is not None and source.has_updates:
            return None
        return self.update_mode or UpdateMode.CUMULATIVE

    def update_mode_summary(self) -> str:
        mode = self.resolved_update_mode()
        if mode is None:
            return "Detected from existing series"
        return mode.value.capitalize()

    def _chain_recovery_guidance(self, next_index: int | None) -> str:
        mode = self.resolved_update_mode()
        if mode is None:
            return "Required documents will be listed after the backup is unlocked."
        if mode == UpdateMode.CUMULATIVE:
            label = f"update {next_index:02d}" if next_index is not None else "the latest update"
            return (
                f"Keep the original backup and {label}, plus your recovery sheets and kit. "
                "Earlier updates are only needed to restore earlier versions."
            )
        if next_index is None:
            return "Recovery requires the original backup and every update."
        return f"Recovery requires the original backup and updates 01 through {next_index:02d}."

    def _recovery_sheet_output_path(
        self,
        assessment: AddFilesAssessment | None,
    ) -> Path | None:
        return assessment.recovery_sheet_output_dir if assessment is not None else None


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


def _saved_documents(paths: Sequence[Path]) -> tuple[CreatedDocument, ...]:
    """The saved PDFs in the order they were made, without those that are gone.

    The update is good without the numbers, so a PDF that can't be read only has none.
    """

    kinds: tuple[DocumentKind, ...] = ("backup", "guide", *("sheet" for _ in paths[2:]))
    documents = []
    for kind, path in zip(kinds, paths, strict=True):
        pages: int | None = None
        try:
            pages = len(PdfReader(path).pages)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError, PdfReadError):
            pass
        documents.append(CreatedDocument(path=path, kind=kind, pages=pages))
    return tuple(documents)


@dataclass(frozen=True, slots=True, kw_only=True)
class UpdateCount:
    """What was found out about one version of an update.

    - ``key`` tells whether it still belongs to the update on screen: ask ``is_of``.
    - ``rows`` are the added files and folders with their sizes, and what is wrong with them.
    - ``measure`` is how much they are together.
    - ``plan`` has the pages. None while they are not counted, and when ``problem`` says why not.
    - ``problem_paths`` are the files to leave out to solve it.
    """

    key: str = field(repr=False)
    rows: tuple[file_scan.FileRow, ...] = ()
    measure: file_scan.InputMeasure | None = None
    plan: PagePlan | None = None
    problem: TaskIssue | None = None
    problem_paths: tuple[Path, ...] = ()

    def is_of(self, state: AddFilesTaskState) -> bool:
        return self.key == update_count_key(state)


# None of these is of any use for the pages: where it is saved, and which answer was given.
_NOT_COUNTED = {"output_dir", "allow_stale_head", "expected_head_doc_hash"}


def update_count_key(state: AddFilesTaskState) -> str:
    """Name the version of an update that decides its pages. Reads nothing from the disk."""

    parts = (state.model_dump(exclude=_NOT_COUNTED), state.answered)
    return hashlib.blake2b(repr(parts).encode(), key=_KEY_SECRET, digest_size=16).hexdigest()


def new_file_rows(state: AddFilesTaskState) -> tuple[file_scan.FileRow, ...]:
    """The added files and folders as they are listed before anybody has looked at them."""

    folders = frozenset(state.input_dirs)
    return tuple(
        file_scan.FileRow(key=str(path), name=path.name or str(path), folder=path in folders)
        for path in state.new_files
    )


def measure_update(state: AddFilesTaskState) -> UpdateCount:
    """Look at the added files, without reading them. Call it from a worker."""

    key = update_count_key(state)
    if not state.new_files:
        return UpdateCount(key=key)
    rows = tuple(
        file_scan.measured_row(row, file_scan.measure_input(Path(row.key)))
        for row in new_file_rows(state)
    )
    measure = file_scan.measure_inputs(state.new_files)
    return UpdateCount(
        key=key,
        rows=rows,
        measure=measure,
        problem=_files_problem(state, measure),
        problem_paths=measure.problem_paths,
    )


def update_base(state: AddFilesTaskState, snapshot: OpenBackupSnapshot) -> Path | None:
    """The folder that the names in the backup start from. Looks at the disk.

    None leaves it to the core, which takes the closest folder around the files. That fits as soon
    as there is a file or a second folder. A folder alone would lose its own name, and all that it
    doesn't have would count as taken out. So its name stays, unless it is the folder that the
    backup was made from: then it has at least half of the files of the backup.
    """

    if state.base_dir is not None or state.input_paths or len(state.input_dirs) != 1:
        return state.base_dir
    (folder,) = state.input_dirs
    known = snapshot.newest.files if snapshot.newest is not None else ()
    found = sum(os.path.isfile(folder / path) for path, _size in known)
    return folder if known and found * 2 >= len(known) else folder.parent


def _with_shown_base(state: AddFilesTaskState, snapshot: OpenBackupSnapshot) -> AddFilesTaskState:
    """A copy of the task that names the files as the screen says. Looks at the disk."""

    run = state.model_copy()
    run.base_dir = update_base(state, snapshot)
    run.use_saved_base_dir = False
    return run


def count_update(
    state: AddFilesTaskState, snapshot: OpenBackupSnapshot, measured: UpdateCount
) -> UpdateCount:
    """Make the update in memory and count the pages it takes.

    It says no more than ``measured`` when that has a problem, and while the question whether the
    backup is the newest is open. This unlocks the backup: call it from a worker, with a copy of
    the task, while nothing else uses its recovery session.
    """

    if measured.measure is None or measured.problem is not None or not state.answered:
        return measured
    code = "ADD_FILES_PAGES_NOT_COUNTED"
    try:
        return replace(measured, plan=_plan_update_pages(state, snapshot))
    except AddFilesWorkflowError as error:
        code = problem_code(error)
    except PagesDoNotFit as error:
        code = "ADD_FILES_PASSPHRASE_TOO_LONG" if error.kind == "sheet" else code
    except (OSError, RuntimeError, ValueError):
        # Its text can have anything in it, so nobody gets to see it.
        pass
    return replace(measured, problem=update_problem(code))


def _plan_update_pages(state: AddFilesTaskState, snapshot: OpenBackupSnapshot) -> PagePlan:
    """The pages of the update as it would be made now. Nothing is written."""

    run = _with_shown_base(state, snapshot)
    prepared = prepare_add_files_run(run.to_add_files_request(), session=state.recovery_session)
    output = resolve_add_files_output_settings(prepared, create_layout_debug_dir=False)
    encrypted = encrypt_prepared_extension_document(prepared)
    require_rebuildable_result(prepared, encrypted.built)

    nowhere = Path("unused-page-plan")
    update = ExtensionPublication(
        prepared=prepared,
        encrypted=encrypted,
        paths=StagedExtensionPaths(nowhere, nowhere, (0, 0), (0, 0), nowhere, nowhere),
    )
    service = RenderService(output.config)
    origin = DocumentOrigin(
        kind="extension",
        extension_index=prepared.next_index,
        update_mode=encrypted.built.document.header.update_mode,
        root_doc_id=prepared.root_doc_hash[:DOC_ID_LEN].hex(),
    )
    frames, signature, codes, payloads = build_main_qr_payloads(
        update, output_settings=output, render_service=service
    )
    main = service.qr_inputs(codes, nowhere, qr_payloads=payloads, origin=origin)
    guide = build_recovery_inputs(
        update,
        output_settings=output,
        render_service=service,
        frames=frames,
        auth_frame=signature,
        layout_debug_json_path=lambda _folder, _name: None,
        origin=origin,
    )
    return PagePlan(
        documents=(
            DocumentPages(
                kind="backup", pages=plan_document_summary(main).page_count, codes=len(payloads)
            ),
            DocumentPages(kind="guide", pages=plan_document_summary(guide).page_count),
            *_plan_new_sheets(
                state.new_sheets,
                PagePlanRequest(
                    estimate=_ANY_ESTIMATE,
                    recovery=state.new_sheets,
                    signing_recovery=None,
                    design=output.config.design_name,
                    paper_size=output.config.paper_size,
                    config_path=state.config_path,
                    own_passphrase=prepared.encryption_passphrase,
                ),
            ),
        ),
        exact=True,
    )


# The pages of a sheet depend on the passphrase alone, and not on how large the backup is.
_ANY_ESTIMATE = BackupEstimate(
    file_count=1, input_bytes=1, document_bytes=1, backup_pages=1, qr_count=1, encrypted_bytes=1
)


def _plan_new_sheets(
    sheets: SheetQuorum | None, request: PagePlanRequest
) -> tuple[DocumentPages, ...]:
    if sheets is None:
        return ()
    documents = plan_backup_pages(request).documents
    return tuple(document for document in documents if document.kind == "sheet")


def update_documents(state: AddFilesTaskState) -> PagePlan:
    """Name the PDFs without counting their pages, which takes no time."""

    total = state.new_sheets.total if state.new_sheets is not None else 0
    return PagePlan(
        documents=(
            DocumentPages(kind="backup", pages=None),
            DocumentPages(kind="guide", pages=None),
            *(
                DocumentPages(kind="sheet", pages=None, number=number, total=total)
                for number in range(1, total + 1)
            ),
        ),
        exact=False,
    )


def update_name(snapshot: OpenBackupSnapshot) -> str:
    """The name of the update that is made, for the start of a line."""

    return (snapshot.next_update or "update").capitalize()


def update_rows(
    plan: PagePlan, snapshot: OpenBackupSnapshot, *, counting: bool = False
) -> tuple[DocumentRow, ...]:
    """List the PDFs of the update. The first one has its number."""

    return tuple(
        replace(row, name=update_name(snapshot)) if row.kind == "backup" else row
        for row in document_rows(plan, counting=counting)
    )


_NAMES_ALIKE = "ADD_FILES_NAMES_ALIKE"

# What is wrong in a few words, and what helps.
_PROBLEMS: dict[str, tuple[str, str]] = {
    issue_codes.ADD_FILES_NO_CHANGES: (
        "Nothing new in these files",
        "The backup has them already, just as they are.",
    ),
    issue_codes.DELETE_NOT_SUPPORTED: (
        "An update can't take files out",
        "The backup has more files in this folder than there are now. "
        "Add only the files that are new or changed.",
    ),
    _NAMES_ALIKE: (
        "Names don't match the backup",
        "Some of these files are in the backup under another path. "
        "Set 'Keep paths from' in the options to the folder that the original was made from.",
    ),
    issue_codes.INVALID_INPUT: (
        "These files can't be added",
        "Leave out links. If 'Keep paths from' is set in the options, "
        "it has to be a folder around all of the files.",
    ),
    issue_codes.ADD_FILES_NOT_REBUILDABLE: (
        "Too much for one backup",
        "Add fewer or smaller files, or make a new backup of them.",
    ),
    issue_codes.EXTENSION_TOO_LARGE: (
        "Too much for one update",
        "Add fewer or smaller files, or make a new backup of them.",
    ),
    issue_codes.NOT_FOUND: (
        "A file or folder is gone",
        "One of the files, or the folder to keep paths from, is not there any more.",
    ),
    "ADD_FILES_PASSPHRASE_TOO_LONG": (
        "Passphrase too long",
        "It doesn't fit on a new sheet. Go on without new sheets.",
    ),
    "ADD_FILES_PAGES_NOT_COUNTED": (
        "Pages can't be counted",
        "Check the files and the options.",
    ),
}
_OTHER_PROBLEM = ("This update can't be made", "Check the files and the options.")

_FILE_PROBLEMS: dict[file_scan.InputProblem, str] = {
    "missing": "{what} {be} gone",
    "link": "{what} can't be added: only a link",
    "unreadable": "{what} can't be opened",
    "empty": "No files in there",
    "too_large": "Too much for one update",
    "too_many_files": "Too many files",
}


def problem_code(error: AddFilesWorkflowError) -> str:
    """The code of an error, with one of its own for names that are nearly those of the backup."""

    return _NAMES_ALIKE if "path_aliases" in error.details else error.code


def problem_words(code: str) -> tuple[str, str]:
    """What an error of the core is about, and what helps. Never the text of the error."""

    return _PROBLEMS.get(code, _OTHER_PROBLEM)


def update_problem(code: str) -> TaskIssue:
    return TaskIssue(code=code, message=problem_words(code)[0], section="files")


def _files_problem(state: AddFilesTaskState, measure: file_scan.InputMeasure) -> TaskIssue | None:
    if measure.problem is None:
        return None
    paths = measure.problem_paths
    folders = [path for path in paths if path in state.input_dirs or os.path.isdir(path)]
    noun = "folder" if paths and len(folders) == len(paths) else "file"
    words = _FILE_PROBLEMS[measure.problem].format(
        what=format_count(len(paths), noun), be="is" if len(paths) == 1 else "are"
    )
    return TaskIssue(code=f"ADD_FILES_{measure.problem.upper()}", message=words, section="files")


@dataclass(frozen=True, slots=True)
class UpdateFolderCheck:
    """What was found at the folder of an update. ``pages`` can be loaded if it is one already."""

    folder: Path
    issue: TaskIssue | None = None
    pages: tuple[Path, ...] = ()


def _usable_pages(paths: Sequence[Path]) -> tuple[Path, ...]:
    return check_pages(paths).usable


def check_update_folder(
    folder: Path, *, look: Callable[[Sequence[Path]], tuple[Path, ...]] = _usable_pages
) -> UpdateFolderCheck:
    """Tell what is wrong with the folder. Reads the pages in one that is there already.

    Call it from a worker.
    """

    issue = check_save_folder(folder, must_be_new=True)
    there = issue is not None and issue.code == _IS_THERE and folder.is_dir()
    return UpdateFolderCheck(folder, issue, look((folder,)) if there else ())


_IS_THERE = "SAVE_FOLDER_EXISTS"


def update_folder(
    state: AddFilesTaskState, snapshot: OpenBackupSnapshot, here: Path
) -> Path | None:
    """The new folder of the update, in ``here`` unless the user chose another place.

    None while the backup is not open.
    """

    if snapshot.newest is None or snapshot.versions[0].fingerprint is None:
        return None
    name = extension_output_directory_name(
        bytes.fromhex(snapshot.versions[0].fingerprint), snapshot.newest.index + 1
    )
    parent = state.output_dir.parent if state.output_dir is not None else here
    return file_scan.absolute_path(parent) / name


def update_readiness(
    state: AddFilesTaskState,
    opened: OpenBackup,
    count: UpdateCount | None,
    folder: UpdateFolderCheck | None,
) -> Readiness:
    """Say whether the update can be made now.

    ``count`` is the last one there is. It is left aside when the update has changed since.
    ``folder`` is what ``check_update_folder`` said, or None while it is not back yet.
    """

    snapshot = opened.snapshot
    if snapshot is None or (reason := snapshot.why_not("add_files")) is not None:
        words = reason if snapshot is not None else opened.why_not("add_files")
        return Readiness(words or "", "asks", blocks=True)
    if not state.new_files:
        return Readiness("Choose files to add", "asks", blocks=True)
    count = count if count is not None and count.is_of(state) else None
    if count is not None and count.problem is not None and count.problem_paths:
        label = "Leave it out" if len(count.problem_paths) == 1 else "Leave them out"
        way_out = WayOut("leave_out", label)
        return Readiness(count.problem.message, "wrong", blocks=True, way_out=way_out)
    if folder is not None and folder.issue is not None:
        cannot = cannot_save(folder.issue)
        if folder.issue.code != _IS_THERE:
            return cannot
        return replace(cannot, words=f"{update_name(snapshot)} is already here")
    if opened.asks_newest("add_files"):
        return Readiness("1 question left", "asks", blocks=True)
    if count is not None and count.problem is not None:
        words, detail = problem_words(count.problem.code)
        known = count.problem.code in _PROBLEMS
        return Readiness(
            count.problem.message or words, "wrong", blocks=True, detail=detail if known else None
        )
    plan = count.plan if count is not None else None
    pdfs = format_count((plan or update_documents(state)).pdfs, "PDF")
    if plan is None or plan.pages is None:
        return Readiness(f"{pdfs}, counting pages", "counting", blocks=False)
    return Readiness(f"{pdfs}, {format_count(plan.pages, 'page')}", "ready", blocks=False)


def print_choices(state: AddFilesTaskState, settings: SettingsTaskState) -> tuple[str, str]:
    """The design and the paper size of the update. Without a choice they are the saved ones."""

    return state.design or settings.design, state.paper_size or settings.paper_size


def step_print_choice(
    state: AddFilesTaskState, settings: SettingsTaskState, *, design: int = 0, paper: int = 0
) -> None:
    """Take the next design or paper size (1), or the one before (-1), that goes with the other."""

    now = print_choices(state, settings)
    chosen = 0 if design else 1
    names: Sequence[str] = settings.available_designs if design else paper_size_names()
    place = names.index(now[chosen]) if now[chosen] in names else 0
    for distance in range(1, len(names)):
        name = names[(place + distance * (design or paper)) % len(names)]
        pair = (name, now[1]) if design else (now[0], name)
        try:
            validate_backup_print_options(*pair, None)
        except ValueError:
            continue
        # One after the other, a pair that does not go together could be there for a moment.
        state.design = None
        state.paper_size, state.design = resolve_paper_size(pair[1]).name, pair[0]
        return


def update_options(
    state: AddFilesTaskState, opened: OpenBackup, settings: SettingsTaskState
) -> tuple[ChoiceRow, ...]:
    """The options that few updates need. The first two are of the opened backup."""

    of_backup = {row.key: row for row in restore_choices(opened)}
    mode, density = _mode_steps(state, opened), _density_steps(state, settings)
    fixed = opened.snapshot is not None and opened.snapshot.update_mode is not None
    saved = saved_density(settings)
    return (
        *(of_backup[key] for key in ("source", "signatures") if key in of_backup),
        ChoiceRow(
            key="base_dir",
            label="Keep paths from",
            value="automatic" if state.base_dir is None else display_path(state.base_dir),
            hint="Must match the original",
            changed=state.base_dir != settings.path_value("add_files_base_dir"),
            can_go_down=False,
            can_go_up=False,
            kind="pick",
        ),
        ChoiceRow(
            key="update_mode",
            label="Update holds",
            value=_MODE_WORDS[_MODES[mode.current]],
            hint=(
                "Set by the first update"
                if fixed
                else "All changes: you need only the newest update"
                if mode.current == 0
                else "Only what is new: you need every update"
            ),
            changed=not fixed and mode.current != 0,
            can_go_down=mode.can_go(-1),
            can_go_up=mode.can_go(1),
        ),
        ChoiceRow(
            key="qr_chunk_size",
            label="QR code density",
            value=f"{density.current} bytes",
            hint="More: fewer pages, finer codes",
            changed=density.current != saved,
            can_go_down=density.can_go(-1),
            can_go_up=density.can_go(1),
        ),
    )


def step_update_choice(
    state: AddFilesTaskState, opened: OpenBackup, key: str, step: int, settings: SettingsTaskState
) -> TaskIssue | None:
    """Change a choice of the kind "step". The others are set in a dialog."""

    match key:
        case "sheets":
            return state._sheet_steps().go(step)
        case "needed":
            return state._needed_steps().go(step)
        case "update_mode":
            return _mode_steps(state, opened).go(step)
        case "qr_chunk_size":
            return _density_steps(state, settings).go(step)
    return CANNOT_STEP


def _mode_steps(state: AddFilesTaskState, opened: OpenBackup) -> ChoiceSteps:
    snapshot = opened.snapshot
    fixed = snapshot.update_mode if snapshot is not None else None

    def store(place: int) -> None:
        state.update_mode = None if place == 0 else _MODES[place]

    current = _MODES.index(fixed or state.update_mode or UpdateMode.CUMULATIVE)
    return ChoiceSteps((0, 1) if fixed is None else (), current, store)


def _density_steps(state: AddFilesTaskState, settings: SettingsTaskState) -> ChoiceSteps:
    def choose(density: int | None) -> None:
        state.qr_chunk_size = density

    return density_steps(state.qr_chunk_size, settings, choose)


def update_to_run(
    state: AddFilesTaskState, snapshot: OpenBackupSnapshot, folder: Path
) -> AddFilesTaskState:
    """A copy of the task that makes exactly what is on screen, in ``folder``.

    It can look at the pages, so call it from a worker.
    """

    run = _with_shown_base(state, snapshot)
    if snapshot.update_mode is not None:
        # The series decides. A choice made for another backup would stop the run.
        run.update_mode = None
    run.output_dir = folder
    look_for_sheets_among_pages(run)
    return run


__all__ = [
    "AddFilesTaskState",
    "UpdateCount",
    "UpdateFolderCheck",
    "check_update_folder",
    "count_update",
    "measure_update",
    "new_file_rows",
    "print_choices",
    "problem_code",
    "problem_words",
    "step_print_choice",
    "step_update_choice",
    "update_base",
    "update_count_key",
    "update_documents",
    "update_folder",
    "update_name",
    "update_options",
    "update_readiness",
    "update_rows",
    "update_to_run",
]
