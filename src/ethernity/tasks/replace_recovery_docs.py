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

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import ConfigDict, Field, PrivateAttr, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.crypto.sharding import MAX_SHARES
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME, paper_size_names
from ethernity.tasks.backup_estimate import BackupEstimate
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.backup_snapshot import files_with, scans_in
from ethernity.tasks.choices import CANNOT_STEP, ChoiceKind, ChoiceRow, ChoiceSteps
from ethernity.tasks.common_sections import (
    destination_preview,
    freshness_section,
    unchanged_backup_preview,
    unlock_section,
)
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.models import (
    CreatedDocument,
    DocumentKind,
    PreviewItem,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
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
    BACKUP_RENDER_DOC_TYPES,
    ValidatedPaperSizeName,
    require_workflow_page_size,
)
from ethernity.tasks.page_plan import (
    DocumentPages,
    PagePlan,
    PagePlanRequest,
    PagesDoNotFit,
    plan_backup_pages,
)
from ethernity.tasks.presentation.recovery import recovery_text_summary, unlock_input_summary
from ethernity.tasks.quorum import (
    OptionalSigningDocumentCount,
    RecoveryDocumentCount,
    validate_required_shard_count,
)
from ethernity.tasks.readiness import Readiness, WayOut, cannot_save
from ethernity.tasks.recovery_inputs import (
    SheetKind,
    has_recovery_source,
    has_unlock_inputs,
)
from ethernity.tasks.source_assessment import (
    ContentRecoveryTaskState,
    SourceSelection,
    source_freshness_status,
)
from ethernity.workflows.execution import execute_replacement_recovery
from ethernity.workflows.replacement_recovery.service import (
    require_replacement_recovery_output_available,
)
from ethernity.workflows.shared.requests import ReplacementRecoveryRequest

SIGNING_KEY_RECOVERY_OFF_WARNING = (
    "No separate signing-key recovery sheets will be created. The replacement documents "
    "remain signed."
)


class ReplaceRecoveryDocsTaskState(ContentRecoveryTaskState):
    """Beginner-facing state for creating replacement recovery sheets."""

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

    # How many sheets were needed before there were fewer of them than that.
    _needed_before: int | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _validate_recovery_document_counts(self) -> ReplaceRecoveryDocsTaskState:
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

    def sections(self) -> tuple[TaskSection, ...]:
        source_error = self.parsed_recovery_text().error
        return (
            self.source_section("Existing backup", source_error, self._source_summary()),
            unlock_section(self, "Unlock existing backup"),
            freshness_section(
                source_freshness_status(
                    self.source_paths,
                    expected_head_doc_hash=self.expected_head_doc_hash,
                    allow_stale_head=self.allow_stale_head,
                ),
                self._freshness_summary(),
                "Scan version",
            ),
            self._output_section(),
            TaskSection(
                key="signature",
                title="Signing-key recovery",
                status="ready" if self._creates_signing_key_recovery() else "warning",
                summary=self._signing_key_section_summary(),
                action_label="Change key-sheet options",
            ),
            TaskSection(
                key="recovery",
                title="Recovery sheets",
                status=self._recovery_status(),
                summary=(
                    f"{self.recovery_document_count} new recovery sheets; "
                    f"any {self.recovery_threshold} can restore"
                ),
                action_label="Change recovery method...",
            ),
        )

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
        return self._creates_signing_key_recovery()

    def set_sheet_count(self, count: int) -> None:
        """Make this many sheets. As many are needed as before, as far as there are enough."""

        needed = self._needed_before or self.recovery_threshold
        self.set_recovery_quorum(min(needed, count), count)
        self._needed_before = needed if needed > count else None

    def set_needed(self, needed: int) -> None:
        self.set_recovery_quorum(needed, self.recovery_document_count)
        self._needed_before = None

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

    def step_design(self, designs: Sequence[str], step: int) -> None:
        """Take the next design (1) or the one before (-1) that prints sheets on this paper."""

        self._take_next("design", designs, step)

    def next_paper(self) -> None:
        """Take the next paper size that this design prints sheets on."""

        self._take_next("paper_size", paper_size_names(), 1)

    def _take_next(self, field: str, names: Sequence[str], step: int) -> None:
        current = getattr(self, field)
        place = names.index(current) if current in names else 0
        for distance in range(1, len(names)):
            name = names[(place + step * distance) % len(names)]
            if _prints(**{"design": self.design, "paper_size": self.paper_size, field: name}):
                setattr(self, field, name)
                return

    def validate_task(self) -> TaskValidation:
        issues: list[TaskIssue] = []
        if not has_recovery_source(self):
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_SOURCE_REQUIRED",
                    message="Choose backup documents.",
                    section="source",
                )
            )
        issues.extend(self.recovery_text_issues("REPLACE_RECOVERY_TEXT_INVALID"))
        if not has_unlock_inputs(self):
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_UNLOCK_REQUIRED",
                    message=(
                        "Enter a passphrase or load current recovery sheets "
                        "or exported recovery data."
                    ),
                    section="unlock",
                )
            )
        if self.source_paths and self.expected_head_doc_hash is None and not self.allow_stale_head:
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_HEAD_TRUST_REQUIRED",
                    message=(
                        "Enter a separately saved fingerprint, or accept that "
                        "newer updates may be missing."
                    ),
                    section="freshness",
                )
            )
        issues.extend(self._output_issues())
        issues.extend(self._replacement_option_issues())
        return self.validation_with_source_issues(issues)

    def _output_issues(self) -> tuple[TaskIssue, ...]:
        if self.output_dir is None:
            return (
                TaskIssue(
                    code="REPLACE_RECOVERY_OUTPUT_REQUIRED",
                    message="Choose where replacement recovery sheets will be saved.",
                    section="output",
                ),
            )
        try:
            require_replacement_recovery_output_available(self.output_dir)
        except ValueError as exc:
            return (
                TaskIssue(
                    code="REPLACE_RECOVERY_OUTPUT_EXISTS",
                    message=str(exc),
                    section="output",
                ),
            )
        return ()

    def _output_section(self) -> TaskSection:
        issues = self._output_issues()
        return TaskSection(
            key="output",
            title="Save replacement sheets to",
            status="missing" if self.output_dir is None else "blocked" if issues else "ready",
            summary=display_path(self.output_dir)
            if self.output_dir
            else "No output folder selected.",
            detail=issues[0].message if issues else None,
            action_label="Choose folder...",
        )

    def _replacement_option_issues(self) -> list[TaskIssue]:
        issues: list[TaskIssue] = []
        if (
            self.signing_key_recovery_threshold is not None
            or self.signing_key_recovery_count is not None
        ) and (
            self.signing_key_recovery_threshold is None or self.signing_key_recovery_count is None
        ):
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_QUORUM_REQUIRED",
                    message="Set both required and total key-sheet counts.",
                    section="signature",
                )
            )
        if not self.create_passphrase_recovery and not self._creates_signing_key_recovery():
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_DOCUMENT_TYPE_REQUIRED",
                    message="Choose at least one replacement recovery sheet type.",
                    section="recovery",
                )
            )
        if self.passphrase_replacement_count is not None and not self.create_passphrase_recovery:
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_DISABLED",
                    message="Choose passphrase recovery before setting a replacement count.",
                    section="recovery",
                )
            )
        if self.passphrase_replacement_count is not None and not (
            self.recovery_documents or self.recovery_payload_files
        ):
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_INPUT_REQUIRED",
                    message="Load the existing recovery sheets before replacing them.",
                    section="unlock",
                )
            )
        if (
            self.signing_key_replacement_count is not None
            and not self.signing_key_recovery_payload_files
            and not self.signing_key_recovery_documents
        ):
            issues.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_REPLACEMENT_INPUT_REQUIRED",
                    message="Load exported signing-key data before replacing key sheets.",
                    section="signature",
                )
            )
        return issues

    def source_selection(self) -> SourceSelection | None:
        return self.content_source_selection()

    def preview(self) -> TaskPreview:
        items = [
            PreviewItem(label="Existing backup", detail=self._source_summary()),
            PreviewItem(label="Unlock", detail=unlock_input_summary(self)),
            destination_preview(self.output_dir),
            unchanged_backup_preview(),
        ]
        if self.create_passphrase_recovery:
            if self.passphrase_replacement_count is not None:
                items.append(
                    PreviewItem(
                        label="Passphrase replacement sheets",
                        detail=format_count(self.passphrase_replacement_count, "sheet"),
                    )
                )
            else:
                items.append(
                    PreviewItem(
                        label=f"{self.recovery_document_count} recovery sheets",
                        detail=f"any {self.recovery_threshold} can restore",
                    )
                )
        if self._creates_signing_key_recovery():
            items.append(
                PreviewItem(
                    label="Signing-key sheets",
                    detail=self._signing_key_recovery_summary(),
                )
            )
        if self.signing_key_recovery_payload_files:
            items.append(
                PreviewItem(
                    label="Existing key payloads",
                    detail=format_count(len(self.signing_key_recovery_payload_files), "file"),
                )
            )
        warnings: list[TaskIssue] = []
        warnings.extend(self._freshness_warnings())
        warnings.extend(self._recovery_warnings())
        if not self._creates_signing_key_recovery():
            warnings.append(
                TaskIssue(
                    code="REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF",
                    message=SIGNING_KEY_RECOVERY_OFF_WARNING,
                    severity="warning",
                    section="signature",
                )
            )
        return TaskPreview(
            title="Replacement recovery sheets to create",
            items=tuple(items),
            warnings=tuple(warnings),
        )

    def execution_plan(self) -> TaskExecutionPlan:
        outputs = (self.output_dir,) if self.output_dir is not None else ()
        return TaskExecutionPlan(
            summary=(
                f"Create replacement recovery sheets in {self.output_dir or 'missing output'}"
            ),
            read_paths=self._read_paths(),
            output_paths=outputs,
            writes_files=True,
            safety_notes=(
                "Creates a new folder for the PDFs. The destination must not already exist.",
                "Existing backup files stay unchanged.",
            ),
            trust_notes=(f"Scan version: {self._freshness_summary()}",),
            recovery_notes=(
                f"Passphrase recovery: {self.passphrase_recovery_summary()}",
                f"Signing-key recovery: {self._signing_key_section_summary()}",
                "The new recovery sheets unlock the original backup and any intact version "
                "of its update chain.",
                "Test the new recovery sheets before retiring old sheets. Existing sheets "
                "remain valid while the credentials stay unchanged.",
            ),
        )

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Replacement recovery sheets are not ready.")

        result = execute_replacement_recovery(
            self.to_replacement_recovery_request(), session=self.recovery_session
        )
        output_paths = (
            *result.shard_paths,
            *result.signing_key_shard_paths,
        )
        return TaskExecutionResult(
            status="succeeded",
            message="Replacement recovery sheets created.",
            output_paths=output_paths,
            documents=(
                *_created_sheets("sheet", result.shard_paths),
                *_created_sheets("signing_sheet", result.signing_key_shard_paths),
            ),
            next_steps=(
                "Print every replacement sheet at 100% (actual size).",
                "Test recovery with scans of the required number of matching replacement sheets.",
                "Store the new sheets before retiring the old set.",
            ),
        )

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    def to_replacement_recovery_request(self) -> ReplacementRecoveryRequest:
        return ReplacementRecoveryRequest(
            config_path=self.config_path,
            paper_size=self.paper_size,
            design=self.design,
            recovery_text_file=self.external_recovery_text_file,
            payloads_file=self.payloads_file,
            frames=self.parsed_recovery_text().require_frames(),
            input_label="Pasted recovery text" if self.recovery_text else None,
            input_detail=recovery_text_summary(self.recovery_text) if self.recovery_text else None,
            scan_paths=tuple(self.source_paths),
            passphrase=self.passphrase,
            shard_scan_paths=tuple(self.recovery_documents),
            shard_payload_files=tuple(self.recovery_payload_files),
            signing_key_shard_payload_files=tuple(self.signing_key_recovery_payload_files),
            signing_key_shard_scan_paths=tuple(self.signing_key_recovery_documents),
            expected_head_doc_hash=self.expected_head_doc_hash,
            allow_stale_head=self.allow_stale_head,
            output_dir=self.output_dir,
            shard_threshold=self.recovery_threshold,
            shard_count=self.recovery_document_count,
            signing_key_shard_threshold=self.signing_key_recovery_threshold,
            signing_key_shard_count=self.signing_key_recovery_count,
            passphrase_replacement_count=self.passphrase_replacement_count,
            signing_key_replacement_count=self.signing_key_replacement_count,
            create_passphrase_shards=self.create_passphrase_recovery,
            create_signing_key_shards=self._creates_signing_key_recovery(),
        )

    def _read_paths(self) -> tuple[Path, ...]:
        return self.recovery_read_paths(
            content_paths=(),
            trailing_paths=(
                *self.signing_key_recovery_payload_files,
                *self.signing_key_recovery_documents,
                self.recovery_text_file,
                self.payloads_file,
            ),
        )

    def _creates_signing_key_recovery(self) -> bool:
        return bool(
            self.create_signing_key_recovery
            or self.signing_key_replacement_count is not None
            or self.signing_key_recovery_threshold is not None
            or self.signing_key_recovery_count is not None
        )

    def signing_key_recovery_quorum(self) -> tuple[int, int]:
        return (
            self.signing_key_recovery_threshold or self.recovery_threshold,
            self.signing_key_recovery_count or self.recovery_document_count,
        )

    def _signing_key_recovery_summary(self) -> str:
        if self.signing_key_replacement_count is not None:
            return format_count(self.signing_key_replacement_count, "replacement sheet")
        threshold, count = self.signing_key_recovery_quorum()
        return f"{count} key sheets; any {threshold} can recover the key"

    def _signing_key_section_summary(self) -> str:
        if not self._creates_signing_key_recovery():
            return "No separate key sheets"
        return self._signing_key_recovery_summary()

    def passphrase_recovery_summary(self) -> str:
        if not self.create_passphrase_recovery:
            return "No passphrase recovery sheets"
        if self.passphrase_replacement_count is not None:
            return f"Replace {format_count(self.passphrase_replacement_count, 'sheet')}"
        return (
            f"{format_count(self.recovery_document_count, 'sheet')}; "
            f"any {self.recovery_threshold} can restore"
        )

    def _recovery_status(self) -> TaskSectionStatus:
        if self.recovery_threshold == 2 and self.recovery_document_count == 3:
            return "ready"
        return "warning"

    def _recovery_warnings(self) -> tuple[TaskIssue, ...]:
        if self.recovery_threshold == 2 and self.recovery_document_count == 3:
            return ()
        return (
            TaskIssue(
                code="REPLACE_RECOVERY_CUSTOM_QUORUM",
                message=f"Keep at least {self.recovery_threshold} of the "
                f"{self.recovery_document_count} recovery sheets.",
                severity="warning",
                section="recovery",
            ),
        )

    def signing_key_recovery_payloads_summary(self) -> str:
        if not self.signing_key_recovery_payload_files:
            return "No exported key data loaded"
        return format_count(len(self.signing_key_recovery_payload_files), "key data file")

    def _source_summary(self) -> str:
        request = self.source_assessment_request()
        if request is not None and request.source_kind == "recovery_inputs":
            return request.source_summary
        sources = len(self.source_paths)
        if sources:
            return format_count(sources, "scanned page")
        if self.recovery_text:
            return recovery_text_summary(self.recovery_text)
        if self.recovery_text_file is not None:
            return display_path(self.recovery_text_file)
        if self.payloads_file is not None:
            return display_path(self.payloads_file)
        return "Choose backup documents."

    def _freshness_summary(self) -> str:
        if not self.source_paths:
            return "Recovery text or backup payload"
        if self.expected_head_doc_hash is not None:
            return "Latest fingerprint provided"
        if self.allow_stale_head:
            return "Latest loaded version accepted"
        return "Confirm the scans contain the latest version"

    def _freshness_warnings(self) -> tuple[TaskIssue, ...]:
        if not self.source_paths or not self.allow_stale_head:
            return ()
        return (
            TaskIssue(
                code="REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED",
                message="These scans may not contain the latest backup version.",
                severity="warning",
                section="freshness",
            ),
        )


def _prints(design: str, paper_size: str) -> bool:
    try:
        require_workflow_page_size(design, paper_size, candidate_doc_types=BACKUP_RENDER_DOC_TYPES)
    except ValueError:
        return False
    return True


def _created_sheets(kind: DocumentKind, paths: Sequence[str | Path]) -> Iterator[CreatedDocument]:
    """Name the saved PDFs, with their pages when they can be read, without those that are gone."""

    for path in map(Path, paths):
        pages = None
        try:
            pages = len(PdfReader(path).pages)
        except (OSError, ValueError, PdfReadError) as error:
            if isinstance(error, FileNotFoundError | NotADirectoryError):
                continue
        yield CreatedDocument(path=path, kind=kind, pages=pages)


@dataclass(frozen=True, slots=True)
class SheetSet:
    """The sheets of one kind that are printed.

    ``quorum`` is that of the whole set. ``numbers`` are the ones to print: all of a new set, or
    with ``again`` some that are missing in the old one.
    """

    quorum: SheetQuorum
    numbers: tuple[int, ...]
    again: bool = False

    @classmethod
    def new(cls, needed: int, total: int) -> SheetSet:
        return cls(SheetQuorum(needed, total), tuple(range(1, total + 1)))


@dataclass(frozen=True, slots=True)
class NewSheets:
    """What Replace sheets prints: recovery sheets, sheets for the signing key, or both."""

    recovery: SheetSet | None
    signing: SheetSet | None = None

    def plan(self, pages: int | None = None) -> PagePlan:
        """The PDFs, one for each sheet. ``pages`` is how many each has, once that is known."""

        kinds: tuple[tuple[DocumentKind, SheetSet | None], ...] = (
            ("sheet", self.recovery),
            ("signing_sheet", self.signing),
        )
        return PagePlan(
            documents=tuple(
                DocumentPages(kind=kind, pages=pages, number=number, total=printed.quorum.total)
                for kind, printed in kinds
                if printed is not None
                for number in printed.numbers
            ),
            exact=True,
        )


# What becomes of the old sheets.
OLD_SHEETS_WORK = "Enough of the old sheets still open it."
SHEETS_DO_NOT_MIX = "Old and new sheets don't mix."
WORKS_WITH_THE_REST = "It works with the sheets you have left."


def about_the_old_sheets(sheets: NewSheets) -> str:
    """Say what becomes of the recovery sheets that were printed before."""

    if sheets.recovery is None:
        return "The recovery sheets stay as they are."
    if sheets.recovery.again:
        return WORKS_WITH_THE_REST
    return f"{OLD_SHEETS_WORK} {SHEETS_DO_NOT_MIX}"


def new_sheets(
    state: ReplaceRecoveryDocsTaskState, snapshot: OpenBackupSnapshot | None
) -> NewSheets:
    """Work out what is printed. Without enough old sheets it is always a new set."""

    recovery = signing = None
    if state.create_passphrase_recovery:
        recovery = _again(
            state.passphrase_replacement_count, printable_again(state, snapshot, "passphrase")
        ) or SheetSet.new(state.recovery_threshold, state.recovery_document_count)
    if state.makes_signing_key_sheets:
        signing = _again(
            state.signing_key_replacement_count, printable_again(state, snapshot, "signing_key")
        ) or SheetSet.new(*state.signing_key_recovery_quorum())
    return NewSheets(recovery, signing)


def printable_again(
    state: ReplaceRecoveryDocsTaskState, snapshot: OpenBackupSnapshot | None, kind: SheetKind
) -> SheetSet | None:
    """The missing sheets of the old set, when enough of the others were loaded from files."""

    count = snapshot.sheet_count(kind) if snapshot is not None else None
    if snapshot is None or count is None or not count.complete or not count.others:
        return None
    if kind == "passphrase":
        # Beside a passphrase the task gets no sheets.
        loaded = bool(state.recovery_documents or state.recovery_payload_files)
    else:
        loaded = bool(files_with(snapshot.sheets, kind))
    return SheetSet(SheetQuorum(count.needed, count.total), count.others, True) if loaded else None


def _again(count: int | None, missing: SheetSet | None) -> SheetSet | None:
    if count is None or missing is None:
        return None
    return SheetSet(missing.quorum, missing.numbers[:count], True)


# The steps of "Print" and "Signing key" that are no number of sheets to print again.
_NONE, _NEW_SET = -1, 0


def replace_choices(
    state: ReplaceRecoveryDocsTaskState, opened: OpenBackup
) -> tuple[ChoiceRow, ...]:
    """The choices beside the pages."""

    steps = _steps(state, opened.snapshot)
    printed, signing = steps["print"].current, steps["signing_key"].current
    missing = printable_again(state, opened.snapshot, "passphrase")
    missing_keys = printable_again(state, opened.snapshot, "signing_key")
    recovery = new_sheets(state, opened.snapshot).recovery
    quorum = recovery.quorum if recovery is not None else None
    again = "Or only sheets that are missing"
    load = "To print an old sheet again, load the others"
    return (
        _row(
            steps,
            "print",
            "Print",
            _print_words(printed, missing, new="a new set"),
            hint=load if missing is None else again,
            changed=printed != _NEW_SET,
            # Without old sheets there is nothing to step to, so it asks for them.
            kind="pick" if missing is None and signing == _NONE else "step",
        ),
        _row(
            steps,
            "sheets",
            "Sheets",
            str(quorum.total) if quorum is not None else "none",
            changed=state.recovery_document_count != 3,
        ),
        _row(
            steps,
            "needed",
            "Needed",
            str(quorum.required) if quorum is not None else "none",
            changed=state.recovery_threshold != 2,
        ),
        _row(
            steps,
            "signing_key",
            "Signing key",
            "no sheets"
            if signing == _NONE
            else _print_words(signing, missing_keys, new="own sheets"),
            hint="Adding files and new sheets need it",
            changed=signing != _NONE,
        ),
    )


def _row(
    steps: Mapping[str, ChoiceSteps],
    key: str,
    label: str,
    value: str,
    *,
    changed: bool,
    hint: str | None = None,
    kind: ChoiceKind = "step",
) -> ChoiceRow:
    """A choice with what ``steps`` say about it. Without any it can't be stepped."""

    choice = steps.get(key, ChoiceSteps((), 0, lambda _value: CANNOT_STEP))
    down, up = (kind == "step" and choice.can_go(step) for step in (-1, 1))
    return ChoiceRow(
        key=key,
        kind=kind,
        label=label,
        hint=hint,
        value=value,
        can_go_down=down,
        can_go_up=up,
        changed=changed,
    )


def _print_words(step: int, missing: SheetSet | None, *, new: str) -> str:
    if step == _NONE:
        return "none"
    if step == _NEW_SET or missing is None:
        return new
    return f"only sheet {missing.numbers[0]}" if step == 1 else f"{step} old sheets"


def replace_options(
    state: ReplaceRecoveryDocsTaskState, opened: OpenBackup
) -> tuple[ChoiceRow, ...]:
    """The choices that few people need."""

    source, snapshot = opened.source, opened.snapshot
    if source is None:
        return ()
    steps = _steps(state, snapshot)
    reading = snapshot is None and bool(opened.sheet_files)
    old_keys = snapshot is not None and snapshot.sheet_count("signing_key") is not None
    rows = [
        _row(
            steps,
            "source",
            "Read from",
            _SOURCES[source.form],
            hint="Text typed off the pages",
            changed=not source.takes_files,
        ),
        _row(
            steps,
            "signing_sheets_from",
            "Signing key from",
            "being read" if reading else "its old sheets" if old_keys else "backup",
            hint="To print one of those again",
            changed=reading or old_keys,
            kind="pick",
        ),
    ]
    signing = new_sheets(state, snapshot).signing
    if signing is not None and not signing.again:
        own, quorum = state.signing_key_recovery_count is not None, signing.quorum
        total, required = str(quorum.total), str(quorum.required)
        rows += [
            _row(steps, "signing_sheets", "Signing key sheets", total, changed=own),
            _row(steps, "signing_needed", "Signing key sheets needed", required, changed=own),
        ]
    return tuple(rows)


_SOURCES = {
    "folder": "pages",
    "files": "pages",
    "text": "pasted text",
    "text_file": "a text file",
    "export": "exported codes",
}


def step_replace_choice(
    state: ReplaceRecoveryDocsTaskState, opened: OpenBackup, key: str, step: int
) -> TaskIssue | None:
    """Move a choice to a value after (1) or before (-1) the one it has."""

    steps = _steps(state, opened.snapshot).get(key)
    return CANNOT_STEP if steps is None else steps.go(step)


def _steps(
    state: ReplaceRecoveryDocsTaskState, snapshot: OpenBackupSnapshot | None
) -> dict[str, ChoiceSteps]:
    sheets = new_sheets(state, snapshot)
    recovery, signing = sheets.recovery, sheets.signing
    can_change = recovery is not None and not recovery.again
    total, needed = state.recovery_document_count, state.recovery_threshold

    def print_again(step: int) -> None:
        state.passphrase_replacement_count = step if step > _NEW_SET else None
        state.create_passphrase_recovery = step != _NONE

    def signing_key(step: int) -> None:
        state.set_signing_key_sheets(step != _NONE)
        if step > _NEW_SET:
            state.signing_key_replacement_count = step
        if step == _NONE and not state.create_passphrase_recovery:
            # Something has to be printed.
            print_again(_NEW_SET)

    steps = {
        "print": ChoiceSteps(
            range(
                _NONE if signing is not None else _NEW_SET,
                _how_many(printable_again(state, snapshot, "passphrase")) + 1,
            ),
            _step_of(recovery),
            print_again,
        ),
        "sheets": ChoiceSteps(
            range(1, MAX_SHARES + 1) if can_change else (), total, state.set_sheet_count
        ),
        "needed": ChoiceSteps(range(1, total + 1) if can_change else (), needed, state.set_needed),
        "signing_key": ChoiceSteps(
            range(_NONE, _how_many(printable_again(state, snapshot, "signing_key")) + 1),
            _step_of(signing),
            signing_key,
        ),
    }
    if signing is not None and not signing.again:
        required, count = signing.quorum.required, signing.quorum.total
        steps["signing_sheets"] = ChoiceSteps(
            range(1, MAX_SHARES + 1),
            count,
            lambda value: state.set_signing_key_quorum(required, value),
        )
        steps["signing_needed"] = ChoiceSteps(
            range(1, count + 1),
            required,
            lambda value: state.set_signing_key_quorum(value, count),
        )
    return steps


def _how_many(missing: SheetSet | None) -> int:
    return len(missing.numbers) if missing is not None else 0


def _step_of(printed: SheetSet | None) -> int:
    if printed is None:
        return _NONE
    return len(printed.numbers) if printed.again else _NEW_SET


def new_sheets_folder(state: ReplaceRecoveryDocsTaskState, start: Path) -> Path:
    """The folder that the sheets are saved in: the chosen one, or one in ``start``."""

    return state.output_dir or start / "replacement-recovery-docs"


def check_new_sheets_folder(path: Path) -> TaskIssue | None:
    """Tell what is wrong with the folder. It has to be new. Call it from a worker."""

    return check_save_folder(path, must_be_new=True)


@dataclass(frozen=True, slots=True)
class CountedSheets:
    """How many pages the sheets have, or why that can't be told."""

    plan: PagePlan
    problem: TaskIssue | None = None


def count_new_sheets(state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> CountedSheets:
    """Lay out sheets of the right size and count their pages. Call it from a worker."""

    recovery, signing = sheets.recovery, sheets.signing
    try:
        plan = plan_backup_pages(
            PagePlanRequest(
                # Only the sheets are looked at. What else there is makes no difference to them.
                estimate=BackupEstimate(1, 1, 1, backup_pages=1, qr_count=1, encrypted_bytes=1),
                recovery=recovery.quorum if recovery is not None else None,
                signing_recovery=signing.quorum if signing is not None else None,
                design=state.design,
                paper_size=state.paper_size,
                config_path=state.config_path,
                own_passphrase=state.passphrase,
            )
        )
    except PagesDoNotFit:
        return CountedSheets(sheets.plan(), _DO_NOT_FIT)
    except (OSError, RuntimeError, ValueError):
        # The error can hold the passphrase: drop it.
        return CountedSheets(sheets.plan(), _NOT_COUNTED)
    pages = next(
        document.pages for document in plan.documents if document.kind in ("sheet", "signing_sheet")
    )
    return CountedSheets(sheets.plan(pages))


_DO_NOT_FIT = TaskIssue(
    code="REPLACE_RECOVERY_SHEETS_DO_NOT_FIT",
    message="Doesn't fit this design",
    section="recovery",
)
_NOT_COUNTED = TaskIssue(
    code="REPLACE_RECOVERY_SHEETS_NOT_COUNTED",
    message="Pages can't be counted",
    section="recovery",
)


def replace_readiness(
    sheets: NewSheets,
    counted: CountedSheets | None,
    folder_check: TaskIssue | None,
    *,
    asks_newest: bool,
) -> Readiness:
    """Say whether the sheets of an opened backup can be made now.

    ``counted`` is None while the pages are counted. ``folder_check`` is what the check of the
    folder said, and ``asks_newest`` is whether it is still open which update is the last one.
    """

    if asks_newest:
        return Readiness(
            "1 question left", "asks", blocks=True, detail="Is there a newer update? Answer first."
        )
    if folder_check is not None and folder_check.severity == "error":
        if folder_check.code != "SAVE_FOLDER_EXISTS":
            return cannot_save(folder_check)
        return Readiness(
            "Already here",
            "wrong",
            blocks=True,
            way_out=WayOut("change_folder", "Change folder"),
            detail=folder_check.message,
        )
    if counted is not None and counted.problem is not None:
        return Readiness(counted.problem.message, "wrong", blocks=True)
    plan = counted.plan if counted is not None else sheets.plan()
    pdfs = format_count(plan.pdfs, "PDF")
    if plan.pages is None:
        return Readiness(f"{pdfs}, counting pages", "counting", blocks=False)
    return Readiness(f"{pdfs}, {format_count(plan.pages, 'page')}", "ready", blocks=False)


def replace_to_run(
    state: ReplaceRecoveryDocsTaskState, snapshot: OpenBackupSnapshot, start: Path
) -> ReplaceRecoveryDocsTaskState:
    """A copy of the task that makes exactly the sheets on screen. Call it from a worker."""

    sheets = new_sheets(state, snapshot)
    run = state.model_copy()
    run.output_dir = new_sheets_folder(state, start).expanduser().absolute()
    recovery, signing = _step_of(sheets.recovery), _step_of(sheets.signing)
    run.passphrase_replacement_count = recovery if recovery > _NEW_SET else None
    run.signing_key_replacement_count = signing if signing > _NEW_SET else None
    if signing > _NEW_SET:
        # The core takes these as old sheets only when they are not among the pages.
        old = scans_in(files_with(snapshot.sheets, "signing_key"))
        run.signing_key_recovery_documents = [path for path in run.source_paths if path in old]
        run.source_paths = [path for path in run.source_paths if path not in old]
    look_for_sheets_among_pages(run)
    return run
