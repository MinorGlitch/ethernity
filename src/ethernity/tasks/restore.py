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
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, PrivateAttr

from ethernity.tasks.backup_snapshot import Signatures
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.common_sections import unlock_section
from ethernity.tasks.file_scan import (
    FileRow,
    InputMeasure,
    absolute_path,
    format_size,
    is_large_backup,
    rows_by_top_folder,
    with_shares,
)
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
from ethernity.tasks.open_backup import (
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    look_for_sheets_among_pages,
)
from ethernity.tasks.output_checks import check_save_folder
from ethernity.tasks.presentation.recovery import (
    recovery_text_summary,
    signature_source_summary,
    unlock_input_summary,
)
from ethernity.tasks.readiness import Readiness, cannot_save
from ethernity.tasks.recovery_inputs import (
    has_recovery_source,
    has_unlock_inputs,
)
from ethernity.tasks.settings import SettingsTaskState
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

_TRUST_WORDS = {
    "matched_expected_head": "Matched the trusted full fingerprint",
    "internally_consistent": "Signatures valid; newer updates may be missing",
    "unauthenticated": "Restored without verifying authenticity",
}


@dataclass(frozen=True, slots=True, repr=False)
class InspectionKey:
    """Separate immediate input changes from disk revisions read by a worker."""

    inputs: tuple[object, ...]
    source_version: str | None
    sheet_version: str | None


class RestoreTaskState(ContentRecoveryTaskState):
    """Beginner-facing state for restoring files."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    target: RestoreTarget = "latest"
    extension_index: int | None = None
    extension_doc_hash: str | None = None
    output_path: Path | None = None
    allow_unsigned: bool = False

    _credential_revision: object = PrivateAttr(default_factory=object)
    _default_folder: Path | None = PrivateAttr(default=None)

    def __setattr__(self, name: str, value: object) -> None:
        changed = name in {"passphrase", "recovery_text"} and value != getattr(self, name)
        super().__setattr__(name, value)
        if changed:
            self._credential_revision = object()

    def take_default_folder(self, folder: Path) -> None:
        """Restore to this folder, which nobody chose, unless the user chose another one."""

        if self.output_path in (None, self._default_folder):
            self._default_folder = self.output_path = folder

    def comparable_values(self, _settings: SettingsTaskState) -> dict[str, object]:
        """The fields, without a folder that the user did not choose."""

        values = {name: getattr(self, name) for name in type(self).model_fields}
        if self.output_path == self._default_folder:
            values["output_path"] = None
        return values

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
                    value=_TRUST_WORDS[result.trust_basis],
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


def follow_opened_backup(state: RestoreTaskState, opened: OpenBackup) -> None:
    """Take over the opened backup. The chosen version stays as long as it is the same backup."""

    before = _opened_pages(state)
    opened.fill("restore", state)
    if before - _opened_pages(state):
        _choose_newest(state)


def _opened_pages(state: RestoreTaskState) -> set[object]:
    parts = (
        *state.source_paths,
        state.recovery_text,
        state.recovery_text_file,
        state.payloads_file,
    )
    return {part for part in parts if part is not None}


def _choose_newest(state: RestoreTaskState) -> None:
    state.target, state.extension_index, state.extension_doc_hash = "latest", None, None


def chosen_version(state: RestoreTaskState, snapshot: OpenBackupSnapshot) -> LoadedVersion | None:
    """The version to restore. None when the backup isn't open or no longer has a usable one."""

    if state.target == "latest":
        return snapshot.newest
    version = snapshot.version(state.extension_index or 0)
    return version if version is not None and version.state == "usable" else None


def choose_version(
    state: RestoreTaskState, snapshot: OpenBackupSnapshot, index: int
) -> TaskIssue | None:
    """Restore the original with 0, or an update. The newest one stays the newest."""

    version = snapshot.version(index)
    if version is None or version.state != "usable":
        words = f"{version.name.capitalize()}: {version.words}." if version else "It isn't loaded."
        return TaskIssue(code="RESTORE_VERSION_NOT_USABLE", message=words, section="target")
    _choose_newest(state)
    if not version.is_newest:
        state.extension_index = index or None
        state.target = "specific_update" if index else "original"
    return None


def files_to_restore(state: RestoreTaskState, snapshot: OpenBackupSnapshot) -> tuple[FileRow, ...]:
    """One row for each folder and file at the top of the chosen version."""

    version = chosen_version(state, snapshot)
    return with_shares(_folders_first(version.files)) if version is not None else ()


@dataclass(frozen=True, slots=True, kw_only=True)
class FilesInside:
    """The files of a version, folder by folder.

    - ``listed`` has the rows of each folder by its path, and those at the top by "".
    - ``many`` is whether there are so many that it helps to search them, and to see only the
      folders at first.
    """

    listed: Mapping[str, tuple[FileRow, ...]] = field(default_factory=dict)
    many: bool = False

    @property
    def rows(self) -> tuple[FileRow, ...]:
        return self.listed.get("", ())


def files_inside(version: LoadedVersion) -> FilesInside:
    """List every folder of a version. The key of a row is the path in the backup."""

    measure = InputMeasure(
        files=len(version.files), hidden_files=0, bytes=version.size, problem=None, complete=True
    )
    many = is_large_backup(measure, packed_bytes=None, limit_bytes=0)
    listed = _listed_folders(version.files)
    # Few files are all in view, so only they are compared. Of many, the folders are too.
    every_row = (row for rows in listed.values() for row in rows)
    rows = iter(with_shares(every_row, opened=() if many else listed))
    return FilesInside(
        listed={folder: tuple(next(rows) for _ in old) for folder, old in listed.items()},
        many=many,
    )


def find_files(version: LoadedVersion, part: str) -> tuple[FileRow, ...]:
    """The files that have ``part`` in their name, from all folders."""

    rows = (
        FileRow(key=path, name=path.rpartition("/")[2], folder=False, size=size, marked="yes")
        for path, size in version.files
    )
    return with_shares(row for row in rows if part.casefold() in row.name.casefold())


def _listed_folders(
    files: Sequence[tuple[str, int]], folder: str = ""
) -> dict[str, tuple[FileRow, ...]]:
    """The rows of a folder and of all folders in it. The paths of ``files`` start in there."""

    around = f"{folder}/" if folder else ""
    rows = tuple(replace(row, key=f"{around}{row.key}") for row in _folders_first(files))
    listed = {folder: rows}
    within: dict[str, list[tuple[str, int]]] = {}
    for path, size in files:
        name, slash, rest = path.partition("/")
        if slash:
            within.setdefault(f"{around}{name}", []).append((rest, size))
    for inner, inner_files in within.items():
        listed |= _listed_folders(inner_files, inner)
    return listed


def _folders_first(files: Sequence[tuple[str, int]]) -> tuple[FileRow, ...]:
    """The rows at the top. All of them are restored, so all of them count as marked."""

    rows = sorted(rows_by_top_folder(files), key=lambda row: not row.folder)
    return tuple(replace(row, marked="yes") for row in rows)


_FORMS = {
    "folder": "the pages",
    "files": "the pages",
    "text": "typed text",
    "text_file": "a text file",
    "export": "exported codes",
}


def restore_choices(opened: OpenBackup) -> tuple[ChoiceRow, ...]:
    """The options of Restore. They belong to the opened backup and are forgotten with it."""

    source, snapshot = opened.source, opened.snapshot
    if source is None:
        return ()
    all_signed = snapshot is not None and snapshot.signatures == "verified"
    steps = _unsigned_steps(opened)
    apart = source.signature_text or source.signature_codes
    return (
        ChoiceRow(
            key="unsigned_pages",
            label="Unsigned pages",
            value="all are signed" if all_signed else "allow" if steps.current else "don't allow",
            hint="Allow only for pages you trust",
            changed=opened.allow_unsigned and not all_signed,
            can_go_down=steps.can_go(-1),
            can_go_up=steps.can_go(1),
        ),
        ChoiceRow(
            key="signatures",
            label="Signatures from",
            value=apart.name if apart is not None else "the backup",
            hint="When they were kept apart",
            changed=apart is not None,
            can_go_down=False,
            can_go_up=False,
            kind="pick",
        ),
        ChoiceRow(
            key="source",
            label="Read from",
            value=_FORMS[source.form],
            hint="Typed text works too",
            changed=not source.takes_files,
            can_go_down=False,
            can_go_up=False,
            kind="pick",
        ),
    )


def step_restore_choice(opened: OpenBackup, key: str, step: int) -> TaskIssue | None:
    """Change an option of the kind "step". The others are set in a dialog."""

    return _unsigned_steps(opened).go(step) if key == "unsigned_pages" else CANNOT_STEP


def _unsigned_steps(opened: OpenBackup) -> ChoiceSteps:
    snapshot = opened.snapshot
    settled = snapshot is not None and snapshot.signatures == "verified"
    return ChoiceSteps(
        () if settled else (0, 1),
        int(opened.allow_unsigned),
        lambda value: opened.allow_unsigned_pages(bool(value)),
    )


def new_restore_folder(start: Path) -> Path:
    """A folder in ``start`` that is not there yet. Looks at the disk."""

    names = (f"restored-files-{number}" if number > 1 else "restored-files" for number in count(1))
    free = (start / name for name in names if not os.path.lexists(start / name))
    return absolute_path(next(free))


def restore_folder_in(chosen: Path) -> Path:
    """Where the files go when the user chose this folder. Looks at the disk.

    An empty one is taken as it is. In any other one a new folder is made.
    """

    try:
        with os.scandir(chosen) as entries:
            empty = next(entries, None) is None
    except OSError:
        # The check of the new folder in it says what is wrong.
        empty = False
    return absolute_path(chosen) if empty else new_restore_folder(chosen)


def check_restore_folder(path: Path) -> TaskIssue | None:
    """Tell what is wrong with a folder to restore to. It has to be new or empty.

    This looks at the disk, so call it from a worker.
    """

    issue = check_save_folder(path)
    if issue is not None:
        return issue
    try:
        with os.scandir(absolute_path(path)) as entries:
            empty = next(entries, None) is None
    except OSError:
        return TaskIssue(
            code="SAVE_FOLDER_UNUSABLE", message="this folder can't be opened", section="output"
        )
    if empty:
        return None
    return TaskIssue(
        code="SAVE_FOLDER_NOT_EMPTY", message="there are files in it already", section="output"
    )


def restore_readiness(
    state: RestoreTaskState, opened: OpenBackup, folder_check: TaskIssue | None
) -> Readiness:
    """Say whether the files can be restored now. ``folder_check`` is what the folder check said."""

    snapshot = opened.snapshot
    if snapshot is None:
        if opened.source is None:
            return Readiness("Open a backup first", "asks", blocks=True)
        return Readiness("Reading the pages", "counting", blocks=True)
    if snapshot.problem is not None:
        return Readiness(
            snapshot.problem.words, "wrong", blocks=True, detail=snapshot.problem.detail
        )
    if snapshot.phase != "open":
        return Readiness("Unlock it first", "asks", blocks=True, detail=snapshot.needs)
    version = chosen_version(state, snapshot)
    if version is None:
        return Readiness("Choose a version", "asks", blocks=True)
    if state.output_path is None:
        return Readiness("Choose a folder", "asks", blocks=True)
    if folder_check is not None and folder_check.severity == "error":
        return cannot_save(folder_check)
    cautions = []
    if version.is_newest and snapshot.left_out is not None:
        cautions.append(snapshot.left_out.words)
    if snapshot.unsigned:
        cautions.append(unverified_words(snapshot.signatures))
    return Readiness(
        files_words(len(version.files), version.size),
        "ready",
        blocks=False,
        detail=". ".join(cautions) or None,
    )


def unverified_words(signatures: Signatures) -> str:
    """Why nobody vouches for the pages. A wrong signature says more than a missing one."""

    if signatures == "wrong":
        return "The signature does not belong to these pages"
    return "Nobody can tell if these pages were changed"


def files_words(files: int, size: int) -> str:
    return f"{format_count(files, 'file')}, {format_size(size)}"


def restore_to_run(state: RestoreTaskState, snapshot: OpenBackupSnapshot) -> RestoreTaskState:
    """A copy of the task that restores exactly the chosen version. Call it from a worker."""

    version = chosen_version(state, snapshot)
    if version is None:
        raise ValueError("Choose a version to restore.")
    run = state.model_copy()
    _choose_newest(run)
    if not (version.is_newest and snapshot.newest_works):
        # The core would take the newest update, also one that can't be used.
        run.extension_index = version.index or None
        run.target = "specific_update" if version.index else "original"
    if not version.is_newest:
        run.expected_head_doc_hash = None
    look_for_sheets_among_pages(run)
    return run


def was_verified(result: TaskExecutionResult) -> bool:
    """Whether the signatures were checked, by what the run itself says."""

    basis = next((detail.value for detail in result.details if detail.key == "trust_basis"), None)
    return basis in (_TRUST_WORDS["matched_expected_head"], _TRUST_WORDS["internally_consistent"])
