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

from collections.abc import Hashable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, PrivateAttr, model_validator

from ethernity.config import AppConfig, apply_render_style, load_app_config
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto import signing
from ethernity.encoding import framing
from ethernity.encoding.chunking import chunk_payload
from ethernity.formats.manifest import BackupFile, BackupManifest
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME
from ethernity.qr.capacity import choose_frame_chunk_size
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.recovery_kit_index import supports_recovery_kit_index_style
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from ethernity.tasks.backup_estimate import BackupEstimate
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.common_sections import (
    advanced_section,
    backup_destination_section,
    confirmed_source_section,
    destination_preview,
    qr_density_warnings,
    stale_source_warnings,
    unchanged_backup_preview,
    unlock_section,
)
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.models import (
    DocumentKind,
    PreviewItem,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskResultDetail,
    TaskSection,
    TaskValidation,
)
from ethernity.tasks.open_backup import (
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.tasks.output_checks import (
    BACKUP_OUTPUT_NOTE,
    backup_destination_issues,
    check_save_folder,
    generated_output_paths,
    generated_recovery_check_paths,
    planned_backup_output,
)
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
from ethernity.tasks.presentation.recovery import signature_source_summary, unlock_input_summary
from ethernity.tasks.qr_density import density_steps, saved_density
from ethernity.tasks.readiness import Readiness, cannot_save
from ethernity.tasks.recovery_inputs import SheetKind, has_unlock_inputs
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.source_assessment import (
    RecoveryTaskState,
    SourceSelection,
    folder_or_scans_source_selection,
)
from ethernity.workflows.execution import execute_rebuild
from ethernity.workflows.recovery.planning import plan_from_request
from ethernity.workflows.shared.requests import RebuildRequest
from ethernity.workflows.shared.standalone import encode_standalone_backup


class RebuildTaskState(RecoveryTaskState):
    """Beginner-facing state for rebuilding a backup from its latest recoverable state."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    backup_folder: Path | None = None
    output_dir: Path | None = None
    allow_stale_head: bool = False
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    qr_chunk_size: int | None = None
    # The newest version for which the user agreed to a guide with the passphrase in it.
    _agreed_for: str | None = PrivateAttr(default=None)

    def agree_to_print_passphrase(self, snapshot: OpenBackupSnapshot) -> None:
        """The user knows that the new guide alone opens the backup. Another backup asks again."""

        self._agreed_for = _newest_fingerprint(snapshot)

    def may_print_passphrase(self, snapshot: OpenBackupSnapshot) -> bool:
        newest = _newest_fingerprint(snapshot)
        return newest is not None and self._agreed_for == newest

    @model_validator(mode="after")
    def _validate_qr_chunk_size(self) -> RebuildTaskState:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        return self

    def sections(self) -> tuple[TaskSection, ...]:
        return (
            TaskSection(
                key="source",
                title="Existing backup",
                status="ready" if self._has_exactly_one_source() else "missing",
                summary=self._source_summary(),
                action_label="Choose backup folder...",
            ),
            unlock_section(self, "Unlock backup"),
            confirmed_source_section(
                self.expected_head_doc_hash, self.allow_stale_head, self._freshness_summary()
            ),
            backup_destination_section(self.output_dir, "Save rebuilt backup to", required=True),
            advanced_section(
                self._advanced_issues(), self._advanced_warnings(), self._advanced_summary()
            ),
        )

    def validate_task(self) -> TaskValidation:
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
                    message="Enter a passphrase or load recovery sheets or exported recovery data.",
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
        return self.validation_with_source_issues(issues)

    def source_selection(self) -> SourceSelection | None:
        return folder_or_scans_source_selection(
            session=self.recovery_session,
            issue_section="source",
            backup_folder=self.backup_folder,
            scan_paths=self.source_paths,
            config_path=self.config_path,
            auth_text_file=self.auth_text_file,
            auth_payloads_file=self.auth_payloads_file,
        )

    def preview(self) -> TaskPreview:
        warnings = (
            *self._freshness_warnings(),
            *self._advanced_warnings(),
        )
        items = [
            PreviewItem(label="Existing backup", detail=self._source_summary()),
            PreviewItem(label="Unlock", detail=unlock_input_summary(self)),
            PreviewItem(label="Backup version", detail=self._freshness_summary()),
            PreviewItem(
                label="Verification source",
                detail=signature_source_summary(self.auth_text_file, self.auth_payloads_file),
            ),
            destination_preview(
                planned_backup_output(self.output_dir) if self.output_dir is not None else None
            ),
            unchanged_backup_preview(),
            PreviewItem(
                label="Credentials",
                detail="Same passphrase; embedded signing key preserved",
            ),
            PreviewItem(
                label="New documents",
                detail="Backup, recovery guide, and recovery sheets",
            ),
        ]
        if self.qr_chunk_size is not None:
            items.append(PreviewItem(label="QR density", detail=f"{self.qr_chunk_size} bytes"))
        return TaskPreview(
            title="Rebuilt backup to create",
            items=tuple(items),
            warnings=warnings,
        )

    def execution_plan(self) -> TaskExecutionPlan:
        output = planned_backup_output(self.output_dir) if self.output_dir is not None else None
        outputs = (output,) if output is not None else ()
        return TaskExecutionPlan(
            summary=f"Rebuild backup into {display_path(output) if output else 'missing output'}",
            read_paths=self._read_paths(),
            output_paths=outputs,
            writes_files=True,
            safety_notes=(BACKUP_OUTPUT_NOTE,),
            trust_notes=(
                f"Backup version: {self._freshness_summary()}",
                "Latest means the newest valid version in the documents you loaded.",
                "Verification source: "
                f"{signature_source_summary(self.auth_text_file, self.auth_payloads_file)}",
            ),
            recovery_notes=(
                f"Unlock: {unlock_input_summary(self)}",
                "The rebuilt backup gets a new set of recovery sheets.",
                "The passphrase stays the same; an embedded signing key is preserved.",
                "Use Create backup when you need a new passphrase or signing key.",
            ),
        )

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Rebuild is not ready.")

        result = execute_rebuild(self.to_rebuild_request(), session=self.recovery_session)
        output_paths = generated_output_paths(result)
        signing_note = "An embedded signing key is preserved."
        if result.signing_key_preserved is True:
            signing_note = "The signing key is preserved."
        elif result.signing_key_preserved is False:
            signing_note = "A new signing key was created."
        return TaskExecutionResult(
            status="succeeded",
            message="Backup rebuilt.",
            output_paths=output_paths,
            recovery_check_paths=generated_recovery_check_paths(result),
            details=(
                (
                    TaskResultDetail(
                        key="doc_hash", label="Full fingerprint", value=result.doc_hash.hex()
                    ),
                )
                if result.doc_hash is not None
                else ()
            ),
            next_steps=(
                "Print every new PDF at 100% (actual size).",
                "Test recovery from scans of the new backup and recovery sheets before "
                "retiring the old documents.",
                "Keep the sheets with the matching backup version.",
                f"The rebuilt backup uses the same passphrase. {signing_note}",
                "Use Create backup when you need a new passphrase or signing key.",
            ),
        )

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    def to_rebuild_request(self) -> RebuildRequest:
        return RebuildRequest(
            config_path=self.config_path,
            backup_folder=self.backup_folder,
            scan_paths=tuple(self.source_paths),
            output_dir=self.output_dir,
            **self.unlock_request_fields(),
            expected_head_doc_hash=self.expected_head_doc_hash,
            allow_stale_head=self.allow_stale_head,
            paper_size=self.paper_size,
            design=self.design,
            qr_chunk_size=self.qr_chunk_size,
        )

    def _has_exactly_one_source(self) -> bool:
        return (self.backup_folder is not None) != bool(self.source_paths)

    def _read_paths(self) -> tuple[Path, ...]:
        paths = self.recovery_read_paths(
            trailing_paths=(self.auth_text_file, self.auth_payloads_file)
        )
        return (self.backup_folder, *paths) if self.backup_folder is not None else paths

    def _source_summary(self) -> str:
        if self.backup_folder is not None and self.source_paths:
            return "Choose a folder or scans, not both"
        if self.backup_folder is not None:
            return display_path(self.backup_folder)
        if self.source_paths:
            return format_count(len(self.source_paths), "scanned page")
        return "Choose a backup folder or scanned pages."

    def _advanced_summary(self) -> str:
        has_source = self.backup_folder is not None or bool(self.source_paths)
        parts = [
            signature_source_summary(self.auth_text_file, self.auth_payloads_file)
            if has_source or self.auth_text_file is not None or self.auth_payloads_file is not None
            else "Verification available after loading a backup"
        ]
        if self.qr_chunk_size is not None:
            parts.append(f"QR {self.qr_chunk_size} bytes")
        else:
            parts.append("QR from settings")
        return ", ".join(parts)

    def _advanced_warnings(self) -> tuple[TaskIssue, ...]:
        return qr_density_warnings(self.qr_chunk_size, "REBUILD_CUSTOM_QR_DENSITY")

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

    def _freshness_summary(self) -> str:
        if self.expected_head_doc_hash is not None:
            return "Latest fingerprint provided"
        if self.allow_stale_head:
            return "Latest loaded version accepted"
        return "Confirm the loaded documents contain the latest version"

    def _freshness_warnings(self) -> tuple[TaskIssue, ...]:
        return stale_source_warnings(self.allow_stale_head, "REBUILD_STALE_SOURCE_ACCEPTED")


@dataclass(frozen=True, slots=True)
class NewSheets:
    """The sheets that the new backup gets, by those that the old one has.

    Without recovery sheets the passphrase is printed in the guide.
    """

    recovery: SheetQuorum | None = None
    signing_key: SheetQuorum | None = None

    @property
    def passphrase_is_printed(self) -> bool:
        return self.recovery is None


def sheets_to_make(snapshot: OpenBackupSnapshot) -> NewSheets:
    """Find the sheets that the core makes new ones of, as the opened backup counts them."""

    def quorum(kind: SheetKind) -> SheetQuorum | None:
        count = snapshot.sheets_for_rebuild(kind)
        return SheetQuorum(count.needed, count.total) if count is not None else None

    return NewSheets(quorum("passphrase"), None if snapshot.sealed else quorum("signing_key"))


def _newest_fingerprint(snapshot: OpenBackupSnapshot) -> str | None:
    return snapshot.newest.fingerprint if snapshot.newest is not None else None


@dataclass(frozen=True, slots=True)
class RebuiltContents:
    """What goes into the new backup. It is decrypted, so don't keep it."""

    manifest: BackupManifest = field(repr=False)
    files: tuple[BackupFile, ...] = field(repr=False)
    passphrase: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class RebuildCount:
    """The pages of the new backup without its sheets, or why they can't be counted.

    How many sheets there are is only known once they are made. ``key`` tells whether the count
    still belongs to what is on screen: compare it with ``rebuild_count_key``.
    """

    key: Hashable
    plan: PagePlan | None = None
    problem: TaskIssue | None = None

    @property
    def can_be_tried_again(self) -> bool:
        """Whether the same count can come out well later, when something on the disk is back."""

        return self.problem is not None and self.problem.code in (
            BACKUP_NOT_READ.code,
            PAGES_NOT_COUNTED.code,
        )


def rebuild_count_key(
    state: RebuildTaskState, snapshot: OpenBackupSnapshot, settings: SettingsTaskState
) -> Hashable:
    """Name everything that decides the pages. Reads nothing from the disk."""

    return (
        _newest_fingerprint(snapshot),
        sheets_to_make(snapshot),
        state.design,
        state.paper_size,
        state.qr_chunk_size or saved_density(settings),
    )


def read_contents(state: RebuildTaskState) -> RebuiltContents:
    """Decrypt what the new backup will hold. Quick after ``read_backup``, which did it before.

    It uses the session of the opened backup, so hold ``OpenBackup.turn`` meanwhile.
    """

    request = state.to_rebuild_request()
    pages = request.scan_paths or tuple(filter(None, (request.backup_folder,)))
    session = state.recovery_session
    plan = plan_from_request(replace(request.recovery_request(), scan_paths=pages), session=session)
    newest = session.recover_chain(plan)
    return RebuiltContents(
        newest.manifest,
        tuple(BackupFile(entry.path, data, entry.mtime) for entry, data in newest.extracted),
        plan.passphrase,
    )


def count_rebuild(
    state: RebuildTaskState,
    snapshot: OpenBackupSnapshot,
    key: Hashable,
    contents: RebuiltContents,
) -> RebuildCount:
    """Lay the new backup out and count its pages. Call it from a worker."""

    sheets = sheets_to_make(snapshot)
    try:
        config = load_app_config(state.config_path, paper_size=state.paper_size)
        config = apply_render_style(config, state.design)
        if state.qr_chunk_size is not None:
            config = replace(config, qr_chunk_size=state.qr_chunk_size)
        estimate = _estimate(contents, config)
        if estimate is None:
            return RebuildCount(key=key, problem=TOO_LARGE)
        plan = plan_backup_pages(
            PagePlanRequest(
                estimate=estimate,
                recovery=sheets.recovery,
                signing_recovery=sheets.signing_key,
                design=state.design,
                paper_size=state.paper_size,
                config_path=state.config_path,
                own_passphrase=contents.passphrase,
            )
        )
    except PagesDoNotFit:
        return RebuildCount(key=key, problem=DOES_NOT_FIT)
    except (OSError, RuntimeError, ValueError):
        # The text of the error can hold the passphrase, so it goes no further.
        return RebuildCount(key=key, problem=PAGES_NOT_COUNTED)
    documents = tuple(document for document in plan.documents if document.number is None)
    return RebuildCount(key=key, plan=replace(plan, documents=documents))


def _estimate(contents: RebuiltContents, config: AppConfig) -> BackupEstimate | None:
    """Pack the files as the core does and lay out as many codes. None when it is too much."""

    manifest = contents.manifest
    document, raw_payload = encode_standalone_backup(
        contents.files,
        input_origin=manifest.input_origin,
        input_roots=manifest.input_roots,
        sealed=manifest.sealed,
        signing_seed=manifest.signing_seed,
    )
    # The header of age, a nonce, and a tag for each part of 64 KiB.
    size = len(document) + 166 + 16 * max(1, -(-len(document) // 65536))
    if size > MAX_CIPHERTEXT_BYTES:
        return None
    cancellation_point()
    main, no_id = framing.FrameType.MAIN_DOCUMENT, bytes(framing.DOC_ID_LEN)
    frames = chunk_payload(
        bytes(size),
        chunk_size=choose_frame_chunk_size(
            size,
            frame_type=main,
            doc_id=no_id,
            preferred_chunk_size=config.qr_chunk_size,
            payload_codec=config.cli_defaults.backup.qr_payload_codec,
            qr_config=config.qr_config,
        ),
        frame_type=main,
        doc_id=no_id,
    )
    signature = signing.encode_auth_payload(bytes(32), sign_pub=bytes(32), signature=bytes(64))
    frames.append(framing.Frame(framing.VERSION, framing.FrameType.AUTH, no_id, 0, 1, signature))
    cancellation_point()
    pages = plan_document_summary(
        RenderService(config).qr_inputs(
            frames,
            "unused-rebuild-estimate.pdf",
            qr_payloads=("code",) * len(frames),
            origin=DocumentOrigin(kind="rebuilt_backup"),
        )
    ).page_count
    return BackupEstimate(
        len(contents.files), len(raw_payload), len(document), pages, len(frames), size
    )


TOO_LARGE = TaskIssue(code="REBUILD_TOO_LARGE", message="Too much for one backup", section="source")
DOES_NOT_FIT = TaskIssue(
    code="REBUILD_PAGES_DO_NOT_FIT", message="Doesn't fit this design", section="advanced"
)
BACKUP_NOT_READ = TaskIssue(
    code="REBUILD_BACKUP_NOT_READ", message="Pages can't be counted", section="source"
)
PAGES_NOT_COUNTED = TaskIssue(
    code="REBUILD_PAGES_NOT_COUNTED", message="Pages can't be counted", section="advanced"
)

# Why, or what helps, in words that fit into the bar. Never the text of an error.
_ABOUT_PROBLEMS = {
    TOO_LARGE.code: "make several new backups of its files",
    DOES_NOT_FIT.code: "try another design, paper or density",
    BACKUP_NOT_READ.code: "the old backup can't be read",
    PAGES_NOT_COUNTED.code: "check the settings, or count again",
}


def documents_to_rebuild(state: RebuildTaskState) -> PagePlan:
    """Name the PDFs that are made in any case, without counting their pages."""

    documents = [DocumentPages(kind="backup", pages=None), DocumentPages(kind="guide", pages=None)]
    if supports_recovery_kit_index_style(state.design):
        documents.append(DocumentPages(kind="inventory", pages=None))
    return PagePlan(documents=tuple(documents), exact=False)


def rebuilt_names(sheets: NewSheets) -> dict[DocumentKind, str]:
    """What is printed under another name than usual."""

    return {"guide": "Guide with passphrase"} if sheets.passphrase_is_printed else {}


def rebuild_rows(plan: PagePlan, sheets: NewSheets, *, counting: bool) -> tuple[DocumentRow, ...]:
    """List what is printed. Sheets have no number of pages, as nobody knows it before the run."""

    names = rebuilt_names(sheets)
    rows = tuple(
        replace(row, name=names.get(row.kind, row.name))
        for row in document_rows(plan, counting=counting)
    )
    if sheets.recovery is not None:
        rows += (DocumentRow(kind="sheet", name="New recovery sheets", pages=None),)
    if sheets.signing_key is not None:
        rows += (DocumentRow(kind="signing_sheet", name="New signing-key sheets", pages=None),)
    return rows


def rebuild_choices(
    state: RebuildTaskState, opened: OpenBackup, settings: SettingsTaskState
) -> tuple[ChoiceRow, ...]:
    """The options. Where the signatures come from belongs to the opened backup."""

    source = opened.source
    signatures = (source.signature_text or source.signature_codes) if source else None
    saved, steps = saved_density(settings), _density_steps(state, settings)
    hint = "More: fewer pages, finer codes"
    if steps.current != saved:
        more = steps.current > saved
        hint = "Fewer pages, harder to scan" if more else "More pages, easier to scan"
    return (
        ChoiceRow(
            key="signatures",
            kind="pick",
            label="Signatures from",
            value=signatures.name if signatures else "the backup",
            hint="When they were kept apart",
            changed=bool(signatures),
            can_go_down=False,
            can_go_up=False,
        ),
        ChoiceRow(
            key="qr_chunk_size",
            label="QR code density",
            value=f"{steps.current} bytes",
            hint=hint,
            changed=steps.current != saved,
            can_go_down=steps.can_go(-1),
            can_go_up=steps.can_go(1),
        ),
    )


def step_rebuild_choice(
    state: RebuildTaskState, key: str, step: int, settings: SettingsTaskState
) -> TaskIssue | None:
    """Change an option of the kind "step". The signatures are picked in a dialog."""

    return _density_steps(state, settings).go(step) if key == "qr_chunk_size" else CANNOT_STEP


def _density_steps(state: RebuildTaskState, settings: SettingsTaskState) -> ChoiceSteps:
    def choose(density: int | None) -> None:
        state.qr_chunk_size = density

    return density_steps(state.qr_chunk_size, settings, choose)


def step_print_choice(
    state: RebuildTaskState, field: Literal["design", "paper_size"], names: Sequence[str], step: int
) -> None:
    """Take the next design or paper size that goes with the other choices, round and round."""

    now = getattr(state, field)
    place = names.index(now) if now in names else 0
    for distance in range(1, len(names)):
        name = names[(place + distance * step) % len(names)]
        choice = {"design": state.design, "paper_size": state.paper_size} | {field: name}
        try:
            validate_backup_print_options(qr_chunk_size=state.qr_chunk_size, **choice)
        except ValueError:
            continue
        setattr(state, field, name)
        return


def check_rebuild_folder(state: RebuildTaskState, folder: Path) -> TaskIssue | None:
    """Tell what is wrong with the folder to save in. Looks at the disk."""

    issue = check_save_folder(folder)
    if issue is not None and issue.severity == "error":
        return issue
    old = state.backup_folder
    if old is None or not folder.expanduser().resolve().is_relative_to(old.expanduser().resolve()):
        return None
    return TaskIssue(
        code="SAVE_FOLDER_IN_BACKUP", message="the old backup is in this folder", section="output"
    )


def rebuild_readiness(
    state: RebuildTaskState,
    snapshot: OpenBackupSnapshot | None,
    count: RebuildCount | None,
    *,
    asks_newest: bool,
    folder_check: TaskIssue | None,
) -> Readiness:
    """Say whether the new backup can be reviewed. ``count`` is None until there is one."""

    if snapshot is None:
        return Readiness("Open a backup first", "asks", blocks=True)
    refusal = snapshot.refusal("rebuild")
    if refusal is not None:
        kind = "wrong" if snapshot.problem is not None or snapshot.phase == "open" else "asks"
        return Readiness(refusal.words, kind, blocks=True)
    if folder_check is not None and folder_check.severity == "error":
        return cannot_save(folder_check)
    if count is not None and count.problem is not None:
        about = _ABOUT_PROBLEMS.get(count.problem.code)
        return Readiness(count.problem.message, "wrong", blocks=True, detail=about)
    sheets = sheets_to_make(snapshot)
    asks_passphrase = sheets.passphrase_is_printed and not state.may_print_passphrase(snapshot)
    if questions := asks_newest + asks_passphrase:
        return Readiness(f"{format_count(questions, 'question')} left", "asks", blocks=True)
    plan = count.plan if count is not None else None
    if plan is None or plan.pages is None:
        return Readiness("Counting pages", "counting", blocks=False)
    pages = format_count(plan.pages, "page")
    if sheets.passphrase_is_printed:
        words = f"{format_count(plan.pdfs, 'PDF')}, about {pages}"
    else:
        words = f"About {pages} and new sheets"
    return Readiness(words, "ready", blocks=False)


def rebuild_to_run(state: RebuildTaskState, folder: Path) -> RebuildTaskState:
    """A copy of the task that saves in ``folder`` unless another one was chosen.

    The task itself doesn't get the usual folder, or that would count as the user's work. Looks at
    the pages for sheets, so call it from a worker.
    """

    run = state.model_copy()
    if run.output_dir is None:
        run.output_dir = folder
    look_for_sheets_among_pages(run)
    return run
