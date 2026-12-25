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

import os
import stat
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME, paper_size_display_name
from ethernity.render.recovery_kit_index import supports_recovery_kit_index_style
from ethernity.tasks import file_scan
from ethernity.tasks.backup_debug import build_backup_internals_diagnostics
from ethernity.tasks.backup_estimate import BackupEstimate
from ethernity.tasks.backup_facts import (
    RECOMMENDED_RECOVERY,
    BackupFacts,
    RecoveryMethod,
    SheetQuorum,
    SigningKeyMode,
)
from ethernity.tasks.backup_inputs import has_selected_inputs
from ethernity.tasks.choices import CANNOT_STEP, ChoiceRow, ChoiceSteps
from ethernity.tasks.common_sections import (
    advanced_section,
    backup_destination_section,
    qr_density_warnings,
)
from ethernity.tasks.file_summary import display_path, format_count, selected_paths_summary
from ethernity.tasks.models import (
    CreatedDocument,
    DocumentKind,
    PreviewItem,
    TaskDiagnosticBlock,
    TaskDiagnostics,
    TaskExecutionPlan,
    TaskExecutionResult,
    TaskIssue,
    TaskPreview,
    TaskResultDetail,
    TaskSection,
    TaskSectionStatus,
    TaskValidation,
)
from ethernity.tasks.output_checks import (
    BACKUP_OUTPUT_NOTE,
    GeneratedBackupOutputs,
    backup_destination_issues,
    generated_output_paths,
    generated_recovery_check_paths,
    planned_backup_output,
)
from ethernity.tasks.page_layout import (
    BACKUP_RENDER_DOC_TYPES,
    ValidatedPaperSizeName,
    require_workflow_page_size,
)
from ethernity.tasks.quorum import (
    OptionalSigningDocumentCount,
    validate_required_shard_count,
)
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.shown_text import shown_text
from ethernity.workflows.execution import (
    execute_backup,
    prepare_backup,
)
from ethernity.workflows.shared.requests import BackupRequest

ChoiceGroup = Literal["key", "options"]

# Values that go with any other value. Fields are set to these first when several change together,
# because every assignment is checked against the fields around it.
_COMPATIBLE_VALUES: Mapping[str, object] = {
    "recovery_method": "recommended_shards",
    "passphrase": None,
    "passphrase_words": None,
    "signing_key_shard_threshold": None,
    "signing_key_shard_count": None,
}
_SIGNING_FIELDS = frozenset(
    {"signing_key_mode", "signing_key_shard_threshold", "signing_key_shard_count"}
)
_QR_DENSITY_STEPS = range(128, 1537, 128)


@dataclass(frozen=True, slots=True)
class BackupDestination:
    """Where a backup is saved: a new folder inside ``parent``, which is always a full path."""

    parent: Path
    folder_name: str


class BackupTaskState(BaseModel):
    """Beginner-facing state for creating a backup."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    input_paths: list[Path] = Field(default_factory=list)
    input_dirs: list[Path] = Field(default_factory=list)
    base_dir: Path | None = None
    output_dir: Path | None = None
    config_path: Path | None = None
    recovery_method: RecoveryMethod = "recommended_shards"
    shard_threshold: int = RECOMMENDED_RECOVERY.required
    shard_count: int = RECOMMENDED_RECOVERY.total
    passphrase: str | None = Field(default=None, repr=False)
    passphrase_words: int | None = None
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    qr_chunk_size: int | None = None
    signing_key_mode: SigningKeyMode | None = "embedded"
    signing_key_shard_threshold: OptionalSigningDocumentCount = None
    signing_key_shard_count: OptionalSigningDocumentCount = None
    _estimate_request: BackupRequest | None = PrivateAttr(default=None)
    _estimate: BackupEstimate | None = PrivateAttr(default=None)
    _estimate_error: str | None = PrivateAttr(default=None)
    # How many sheets were needed before there were too few of them. More sheets bring it back, so
    # that going down and up again doesn't leave a backup that any single sheet opens.
    _needed_before: int | None = PrivateAttr(default=None)
    _signing_needed_before: int | None = PrivateAttr(default=None)
    # The numbers of the signing key's own sheets while the key is in the backup, and whether it
    # went there only because there were no recovery sheets left.
    _signing_numbers_before: tuple[int | None, int | None] | None = PrivateAttr(default=None)
    _signing_waits_for_sheets: bool = PrivateAttr(default=False)
    # Which of the signing key's fields were chosen when the last recovery sheet went. The others
    # are only stored because the sheets went, and follow the saved settings again after that.
    _signing_chosen_before: frozenset[str] | None = PrivateAttr(default=None)

    @field_validator("shard_threshold")
    @classmethod
    def _validate_recovery_shard_threshold(cls, value: int) -> int:
        return validate_required_shard_count(value, label="recovery document threshold")

    @field_validator("shard_count")
    @classmethod
    def _validate_recovery_shard_count(cls, value: int) -> int:
        if value == 0:
            return value
        return validate_required_shard_count(value, label="recovery document count")

    @model_validator(mode="after")
    def _validate_shards(self) -> BackupTaskState:
        require_workflow_page_size(
            self.design,
            self.paper_size,
            candidate_doc_types=BACKUP_RENDER_DOC_TYPES,
        )
        self._validate_passphrase_options()
        if self.qr_chunk_size is not None and self.qr_chunk_size < 1:
            raise ValueError("QR chunk size must be positive")
        if self.signing_key_shard_threshold is not None and self.signing_key_shard_threshold < 1:
            raise ValueError("signing key threshold must be at least 1")
        if (
            self.signing_key_shard_threshold is not None
            and self.signing_key_shard_count is not None
            and self.signing_key_shard_count < self.signing_key_shard_threshold
        ):
            raise ValueError("signing key shard count must be at least the threshold")
        if self.recovery_method != "custom_shards":
            return self
        if self.shard_threshold < 1:
            raise ValueError("recovery sheet threshold must be at least 1")
        if self.shard_count < self.shard_threshold:
            raise ValueError("recovery sheet count must be at least the threshold")
        return self

    def _validate_passphrase_options(self) -> None:
        if self.passphrase == "":
            raise ValueError("passphrase cannot be empty")
        if (
            self.passphrase is not None
            and self.recovery_method == "single_phrase"
            and not self.passphrase.isprintable()
        ):
            raise ValueError(
                "directly printed passphrase must contain only manually enterable printable text"
            )
        if self.passphrase_words is not None and self.passphrase_words not in MNEMONIC_WORD_COUNTS:
            allowed = ", ".join(str(count) for count in MNEMONIC_WORD_COUNTS)
            raise ValueError(f"generated passphrase word count must be one of {allowed}")
        if self.passphrase is not None and self.passphrase_words is not None:
            raise ValueError("use either a passphrase or generated passphrase words, not both")

    @property
    def marked(self) -> tuple[Path, ...]:
        """The files and folders to back up."""

        return (*self.input_paths, *self.input_dirs)

    def mark_state(self, path: Path) -> file_scan.MarkState:
        return file_scan.mark_state(path, self.marked)

    def mark_lookup(self) -> file_scan.MarkLookup:
        """Return the marks as they are now, to ask about each row of a list or tree."""

        return file_scan.MarkLookup(self.marked)

    def mark(self, path: Path) -> TaskIssue | None:
        """Add a file or folder. A folder takes over the marks inside it."""

        return self._store_marks(file_scan.add_mark(self.marked, path))

    def unmark(self, path: Path) -> TaskIssue | None:
        """Leave out a file or folder, also when it is inside a marked folder.

        That folder is then replaced by the other files and folders in it, so its name is no longer
        stored and files added to it later stay out.
        """

        try:
            marked = file_scan.remove_mark(self.marked, path)
        except (OSError, ValueError):
            return TaskIssue(
                code="BACKUP_FOLDER_UNREADABLE",
                message="The folder around it can't be opened. Leave out the whole folder.",
                section="files",
            )
        return self._store_marks(marked)

    def _store_marks(self, marked: tuple[Path, ...]) -> TaskIssue | None:
        files = set(map(file_scan.absolute_path, self.input_paths))
        folders = set(map(file_scan.absolute_path, self.input_dirs))
        folders.update(path for path in marked if path not in files and os.path.isdir(path))
        return self._store(
            _refused("These files can't be marked.", "files"),
            input_paths=[path for path in marked if path not in folders],
            input_dirs=[path for path in marked if path in folders],
        )

    def held_words(self) -> tuple[str, ...]:
        """Say what would be lost with this task. Never the passphrase itself."""

        words = [
            format_count(len(paths), noun)
            for paths, noun in (
                (self.input_dirs, "marked folder"),
                (self.input_paths, "marked file"),
            )
            if paths
        ]
        if self.passphrase is not None:
            words.append("a typed passphrase")
        return tuple(words)

    def comparable_values(self, settings: SettingsTaskState | None = None) -> dict[str, object]:
        """Return the fields so that two backups with the same choices have the same values.

        Some choices can be stored in two ways: None for the usual or saved value, or the value
        itself. ``settings`` are the saved ones. None stands for the built-in ones.
        Of the passphrase it only says whether there is one.
        """

        signing = self.facts().signing_recovery
        return {
            **{name: getattr(self, name) for name in type(self).model_fields},
            "base_dir": _full_path(self.base_dir),
            "output_dir": self.destination().parent,
            "passphrase": self.passphrase is not None,
            "passphrase_words": self.words_to_make,
            "qr_chunk_size": self.qr_chunk_size or _saved_density(settings or SettingsTaskState()),
            "signing_key_shard_threshold": signing.required if signing else None,
            "signing_key_shard_count": signing.total if signing else None,
        }

    @property
    def words_to_make(self) -> int:
        """How many words a passphrase that is made for the user has."""

        return self.passphrase_words or DEFAULT_PASSPHRASE_WORDS

    def set_base_dir(self, folder: Path | None) -> None:
        """Store paths as seen from this folder. None goes back to the closest shared folder."""

        self.base_dir = _full_path(folder)

    def destination(self) -> BackupDestination:
        output = file_scan.absolute_path(planned_backup_output(_full_path(self.output_dir)))
        return BackupDestination(parent=output.parent, folder_name=output.name)

    def set_sheet_count(self, count: int) -> TaskIssue | None:
        """Choose how many recovery sheets to make, with 0 for none.

        Fewer sheets than needed lowers the number needed, until there are enough again. Without
        sheets the signing key goes in the backup, because its own sheets need these. It stays there
        whatever the saved settings say, and gets its own sheets back together with these.
        """

        if not 0 <= count <= MAX_SHARES:
            return _refused(f"Choose between 0 and {MAX_SHARES} recovery sheets.", "recovery")
        recovery = self.facts().recovery
        needed = self._needed_before or (recovery.required if recovery else self.shard_threshold)
        if count == 0:
            issue = self._store(
                _refused(
                    "Your own passphrase can't be printed as it is, so it needs recovery sheets.",
                    "recovery",
                ),
                recovery_method="single_phrase",
                shard_threshold=self.shard_threshold,
                shard_count=self.shard_count,
            )
        else:
            issue = self._store_quorum(min(needed, count), count)
        if issue is not None:
            return issue
        self._needed_before = needed if needed > count else None
        return self._keep_signing_key_in_backup() if count == 0 else self._release_signing_key()

    def _keep_signing_key_in_backup(self) -> TaskIssue | None:
        """Store it as a choice, so that changed settings don't ask for sheets that need others."""

        waits = self._signing_waits_for_sheets or self.signing_key_mode == "sharded"
        chosen = self._signing_chosen_before
        if chosen is None:
            chosen = _SIGNING_FIELDS & self.model_fields_set
        issue = self._move_signing_key("embedded")
        self._signing_waits_for_sheets = waits
        self._signing_chosen_before = chosen
        return issue

    def _release_signing_key(self) -> TaskIssue | None:
        chosen = self._signing_chosen_before
        if chosen is None:
            return None
        issue = self._move_signing_key("sharded") if self._signing_waits_for_sheets else None
        self.model_fields_set.difference_update(_SIGNING_FIELDS - chosen)
        self._signing_chosen_before = None
        return issue

    def set_needed(self, needed: int) -> TaskIssue | None:
        """Choose how many of the recovery sheets open the backup."""

        recovery = self.facts().recovery
        if recovery is None:
            return _refused("Without recovery sheets there is nothing to choose.", "recovery")
        if not 1 <= needed <= recovery.total:
            return _refused(f"Choose between 1 and {recovery.total} sheets.", "recovery")
        issue = self._store_quorum(needed, recovery.total)
        if issue is None:
            self._needed_before = None
        return issue

    def _store_quorum(self, needed: int, count: int) -> TaskIssue | None:
        recommended = SheetQuorum(needed, count) == RECOMMENDED_RECOVERY
        return self._store(
            _refused("These recovery sheets can't be made.", "recovery"),
            recovery_method="recommended_shards" if recommended else "custom_shards",
            shard_threshold=needed,
            shard_count=count,
        )

    def set_passphrase_words(self, words: int) -> TaskIssue | None:
        """Have a passphrase of this many words made. Drops one of your own."""

        *shorter, longest = MNEMONIC_WORD_COUNTS
        allowed = f"{', '.join(map(str, shorter))} or {longest}"
        return self._store(
            _refused(f"A passphrase has {allowed} words.", "recovery"),
            passphrase=None,
            passphrase_words=words,
        )

    def set_own_passphrase(self, value: str | None) -> TaskIssue | None:
        """Use a passphrase of your own. None goes back to one that is made for you."""

        problem = None if value is None else passphrase_problem(value)
        if problem is not None:
            return _refused(problem, "recovery")
        message = (
            "This passphrase has something in it that can't be printed. "
            "Change it, or make recovery sheets."
        )
        return self._store(_refused(message, "recovery"), passphrase=value, passphrase_words=None)

    def set_signing_key(self, mode: SigningKeyMode) -> TaskIssue | None:
        """Keep the signing key in the backup, or print it on sheets of its own.

        Its own sheets have the numbers they had before, or those of the recovery sheets.
        """

        if mode == "sharded" and self.facts().recovery is None:
            return _refused("Own sheets for the signing key need recovery sheets too.", "recovery")
        return self._move_signing_key(mode)

    def _move_signing_key(self, mode: SigningKeyMode) -> TaskIssue | None:
        numbers = self._signing_numbers_before or (
            self.signing_key_shard_threshold,
            self.signing_key_shard_count,
        )
        own_sheets = mode == "sharded"
        issue = self._store_signing(mode, *(numbers if own_sheets else (None, None)))
        if issue is None:
            self._signing_numbers_before = None if own_sheets else numbers
            self._signing_waits_for_sheets = False
            self._signing_chosen_before = None
        return issue

    def _store_signing(
        self, mode: SigningKeyMode, needed: int | None, count: int | None
    ) -> TaskIssue | None:
        return self._store(
            _refused("These sheets for the signing key can't be made.", "recovery"),
            signing_key_mode=mode,
            signing_key_shard_threshold=needed,
            signing_key_shard_count=count,
        )

    def _set_signing_sheet_count(self, count: int) -> TaskIssue | None:
        needed = self._signing_needed_before or self.facts().signing_quorum.required
        issue = self._store_signing("sharded", min(needed, count), count)
        if issue is None:
            self._signing_needed_before = needed if needed > count else None
        return issue

    def _set_signing_needed(self, needed: int) -> TaskIssue | None:
        issue = self._store_signing("sharded", needed, self.facts().signing_quorum.total)
        if issue is None:
            self._signing_needed_before = None
        return issue

    def _store(self, refusal: TaskIssue, **changes: object) -> TaskIssue | None:
        """Store several values together, or none of them.

        A single assignment that fails keeps the refused value, so the whole backup is checked
        first. The error itself is dropped: it can hold the passphrase.
        """

        try:
            checked = self.model_validate({**self.model_dump(), **changes})
        except ValidationError:
            return refusal
        for name in changes.keys() & _COMPATIBLE_VALUES.keys():
            setattr(self, name, _COMPATIBLE_VALUES[name])
        for name in sorted(changes, key=lambda name: name == "recovery_method"):
            setattr(self, name, getattr(checked, name))
        return None

    def choice_rows(
        self, group: ChoiceGroup, settings: SettingsTaskState | None = None
    ) -> tuple[ChoiceRow, ...]:
        """List the choices of the key panel or of "More options".

        ``settings`` are the saved ones, which the task started with. None stands for the built-in
        ones.
        """

        settings = settings or SettingsTaskState()
        return self._key_rows(settings) if group == "key" else self._option_rows(settings)

    def step_choice(
        self, key: str, step: int, settings: SettingsTaskState | None = None
    ) -> TaskIssue | None:
        """Move a choice to a value after (1) or before (-1) the one it has."""

        steps = self._choice_steps(settings or SettingsTaskState()).get(key)
        return CANNOT_STEP if steps is None else steps.go(step)

    def _choice_steps(self, settings: SettingsTaskState) -> dict[str, ChoiceSteps]:
        facts = self.facts()
        recovery = facts.recovery or SheetQuorum(0, 0)
        steps = {
            "sheets": ChoiceSteps(range(MAX_SHARES + 1), recovery.total, self.set_sheet_count),
            "needed": ChoiceSteps(range(1, recovery.total + 1), recovery.required, self.set_needed),
            "passphrase": ChoiceSteps(
                MNEMONIC_WORD_COUNTS if self.passphrase is None else (),
                self.words_to_make,
                self.set_passphrase_words,
            ),
            "signing_key": ChoiceSteps(
                (0, 1) if facts.recovery else (0,),
                int(facts.signing_recovery is not None),
                lambda own_sheets: self.set_signing_key("sharded" if own_sheets else "embedded"),
            ),
            "qr_chunk_size": self._density_steps(settings),
        }
        if facts.signing_recovery is not None:
            needed, count = facts.signing_recovery.required, facts.signing_recovery.total
            steps["signing_sheets"] = ChoiceSteps(
                range(1, MAX_SHARES + 1), count, self._set_signing_sheet_count
            )
            steps["signing_needed"] = ChoiceSteps(
                range(1, count + 1), needed, self._set_signing_needed
            )
        return steps

    def _density_steps(self, settings: SettingsTaskState) -> ChoiceSteps:
        saved = _saved_density(settings)

        def store(value: int) -> TaskIssue | None:
            # The saved density is left out of the task, so it follows a change in the settings.
            return self._store(
                _refused("This density can't be used.", "advanced"),
                qr_chunk_size=None if value == saved else value,
            )

        return ChoiceSteps({*_QR_DENSITY_STEPS, saved}, self.qr_chunk_size or saved, store)

    def _key_rows(self, settings: SettingsTaskState) -> tuple[ChoiceRow, ...]:
        steps = self._choice_steps(settings)
        started = _started_quorum(settings)
        sheets, needed = steps["sheets"].current, steps["needed"].current
        own_sheets = bool(steps["signing_key"].current)
        own_passphrase = self.passphrase is not None
        words = steps["passphrase"].current
        return (
            _step_row(
                "sheets", "Sheets", str(sheets or "none"), steps, changed=sheets != started.total
            ),
            _step_row(
                "needed", "Needed", str(needed or "none"), steps, changed=needed != started.required
            ),
            _step_row(
                "passphrase",
                "Passphrase",
                "your own" if own_passphrase else f"{words} words",
                steps,
                changed=own_passphrase or words != DEFAULT_PASSPHRASE_WORDS,
                hint=(
                    "Lives in the sheets, never shown"
                    if sheets
                    else "Printed in the recovery guide"
                ),
            ),
            _step_row(
                "signing_key",
                "Signing key",
                "own sheets" if own_sheets else "in the backup",
                steps,
                changed=own_sheets
                != (settings.setting_value("backup_signing_key_mode") == "sharded"),
            ),
        )

    def _option_rows(self, settings: SettingsTaskState) -> tuple[ChoiceRow, ...]:
        steps = self._choice_steps(settings)
        rows = [
            ChoiceRow(
                key="base_dir",
                label="Keep paths from",
                value="automatic" if self.base_dir is None else _folder_name(self.base_dir),
                hint="How names look after a restore",
                changed=_full_path(self.base_dir)
                != _full_path(settings.path_value("backup_base_dir")),
                can_go_down=False,
                can_go_up=False,
                kind="pick",
            ),
            self._density_row(settings, steps),
        ]
        if "signing_sheets" in steps:
            recovery = SheetQuorum(steps["needed"].current, steps["sheets"].current)
            for key, saved, label, usual in (
                ("signing_sheets", "count", "Signing key sheets", recovery.total),
                ("signing_needed", "threshold", "Signing key sheets needed", recovery.required),
            ):
                started = _saved_number(settings, f"backup_signing_key_shard_{saved}", usual)
                value = steps[key].current
                rows.append(_step_row(key, label, str(value), steps, changed=value != started))
        return tuple(rows)

    def _density_row(
        self, settings: SettingsTaskState, steps: Mapping[str, ChoiceSteps]
    ) -> ChoiceRow:
        saved = _saved_density(settings)
        density = steps["qr_chunk_size"].current
        if density > saved:
            hint = "Fewer pages, harder to scan"
        elif density < saved:
            hint = "More pages, easier to scan"
        else:
            hint = "More: fewer pages, finer codes"
        return _step_row(
            "qr_chunk_size",
            "QR code density",
            f"{density} bytes",
            steps,
            changed=density != saved,
            hint=hint,
        )

    def facts(self) -> BackupFacts:
        threshold, count = self._shard_configuration()
        recovery = (
            SheetQuorum(threshold, count) if threshold is not None and count is not None else None
        )
        signing_default = recovery or SheetQuorum(self.shard_threshold, self.shard_count)
        signing_quorum = SheetQuorum(
            self.signing_key_shard_threshold or signing_default.required,
            self.signing_key_shard_count or signing_default.total,
        )
        return BackupFacts(
            recovery_method=self.recovery_method,
            recovery=recovery,
            signing_key_mode=self.signing_key_mode,
            signing_quorum=signing_quorum,
            include_inventory=supports_recovery_kit_index_style(self.design),
            selected_files=len(self.input_paths),
            selected_folders=len(self.input_dirs),
            estimate=self.current_estimate(),
            estimate_error=self.estimate_error(),
        )

    def sections(self) -> tuple[TaskSection, ...]:
        return (
            TaskSection(
                key="files",
                title="Files to back up",
                status=(
                    "ready" if has_selected_inputs(self.input_paths, self.input_dirs) else "missing"
                ),
                summary=selected_paths_summary(
                    input_paths=self.input_paths,
                    input_dirs=self.input_dirs,
                    base_dir=self.base_dir,
                    empty_label="Choose at least one file or folder.",
                ),
                action_label="Choose files...",
            ),
            TaskSection(
                key="recovery",
                title="Recovery method",
                status=self._recovery_status(),
                summary=self._recovery_summary(),
                action_label="Change recovery method...",
            ),
            TaskSection(
                key="print",
                title="Print setup",
                status="ready",
                summary=f"{paper_size_display_name(self.paper_size)}, {self.design.title()}",
                action_label="Change print setup",
            ),
            backup_destination_section(self.output_dir, "Save documents to"),
            advanced_section(
                self._advanced_issues(), self._advanced_warnings(), self._advanced_summary()
            ),
        )

    def validate_task(self) -> TaskValidation:
        issues: list[TaskIssue] = []
        if not has_selected_inputs(self.input_paths, self.input_dirs):
            issues.append(
                TaskIssue(
                    code="BACKUP_FILES_REQUIRED",
                    message="Choose at least one file or folder to back up.",
                    section="files",
                )
            )
        issues.extend(self._advanced_issues())
        issues.extend(backup_destination_issues(self.output_dir))
        return TaskValidation(sections=self.sections(), issues=tuple(issues))

    def preview(self) -> TaskPreview:
        facts = self.facts()
        items = [PreviewItem(label=doc.label, detail=doc.detail) for doc in facts.documents]
        items.append(
            PreviewItem(
                label="Print setup",
                detail=f"{paper_size_display_name(self.paper_size)}, {self.design.title()}",
            )
        )
        if self.qr_chunk_size is not None:
            items.append(PreviewItem(label="QR density", detail=f"{self.qr_chunk_size} bytes"))
        warnings = (
            *self._recovery_warnings(),
            *self._advanced_warnings(),
        )
        return TaskPreview(title="Documents to create", items=tuple(items), warnings=warnings)

    def execution_plan(self) -> TaskExecutionPlan:
        output = planned_backup_output(self.output_dir)
        return TaskExecutionPlan(
            summary=f"Create backup documents in {display_path(output)}",
            read_paths=(*self.input_paths, *self.input_dirs),
            output_paths=(output,),
            writes_files=True,
            safety_notes=(BACKUP_OUTPUT_NOTE,),
            trust_notes=(self._signing_review_note(),),
            recovery_notes=(
                self._recovery_summary(),
                "Store recovery sheets separately from encrypted backup documents.",
            ),
        )

    def execute(self) -> TaskExecutionResult:
        validation = self.validate_task()
        validation.require_ready("Backup is not ready.")

        result = execute_backup(self.to_backup_request())
        output_paths = generated_output_paths(result)
        documents = _created_documents(result, output_paths)
        return TaskExecutionResult(
            status="succeeded",
            message="Backup documents created.",
            output_paths=output_paths,
            recovery_check_paths=generated_recovery_check_paths(result),
            details=_created_document_details(documents, result.doc_hash),
            next_steps=(
                "Print every PDF at 100% (actual size).",
                "Scan the printed pages, then use Restore files to test recovery.",
                "Store recovery sheets separately from the encrypted backup documents.",
            ),
            documents=documents,
        )

    def estimate_request(self) -> BackupRequest | None:
        """Return the inputs that affect print estimates, without recovery secrets."""

        if not has_selected_inputs(self.input_paths, self.input_dirs):
            return None
        return BackupRequest(
            config_path=self.config_path,
            input_paths=tuple(self.input_paths),
            input_dirs=tuple(self.input_dirs),
            base_dir=self.base_dir,
            paper_size=self.paper_size,
            design=self.design,
            qr_chunk_size=self.qr_chunk_size,
            signing_key_mode="embedded",
        )

    def store_estimate(
        self,
        request: BackupRequest,
        estimate: BackupEstimate | None,
        *,
        error: str | None = None,
    ) -> bool:
        if request != self.estimate_request():
            return False
        self._estimate_request = request
        self._estimate = estimate
        self._estimate_error = error
        return True

    def clear_estimate(self) -> None:
        self._estimate_request = None
        self._estimate = None
        self._estimate_error = None

    def current_estimate(self) -> BackupEstimate | None:
        if self._estimate_request != self.estimate_request():
            return None
        return self._estimate

    def estimate_error(self) -> str | None:
        if self._estimate_request != self.estimate_request():
            return None
        return self._estimate_error

    def recoverable_errors(self) -> tuple[TaskIssue, ...]:
        return self.validate_task().issues

    def diagnostics_available(self) -> bool:
        return has_selected_inputs(self.input_paths, self.input_dirs)

    def diagnostics(self) -> TaskDiagnostics:
        if not has_selected_inputs(self.input_paths, self.input_dirs):
            return TaskDiagnostics(title="Backup diagnostics")

        try:
            prepared = prepare_backup(self.to_backup_request())
        except Exception as exc:
            return TaskDiagnostics(
                title="Backup diagnostics",
                blocks=(
                    TaskDiagnosticBlock(
                        title="Preparation Error",
                        content=f"{type(exc).__name__}: {exc}",
                    ),
                ),
            )

        return build_backup_internals_diagnostics(prepared, passphrase=self.passphrase)

    def to_backup_request(self) -> BackupRequest:
        shard_threshold, shard_count = self._shard_configuration()
        return BackupRequest(
            config_path=self.config_path,
            input_paths=tuple(self.input_paths),
            input_dirs=tuple(self.input_dirs),
            base_dir=self.base_dir,
            output_dir=self.output_dir,
            passphrase=self.passphrase,
            passphrase_words=self.passphrase_words,
            shard_threshold=shard_threshold,
            shard_count=shard_count,
            signing_key_mode=self.signing_key_mode,
            signing_key_shard_threshold=self.signing_key_shard_threshold,
            signing_key_shard_count=self.signing_key_shard_count,
            paper_size=self.paper_size,
            design=self.design,
            qr_chunk_size=self.qr_chunk_size,
        )

    def _shard_configuration(self) -> tuple[int | None, int | None]:
        if self.recovery_method == "single_phrase":
            return None, None
        if self.recovery_method == "recommended_shards":
            return RECOMMENDED_RECOVERY.required, RECOMMENDED_RECOVERY.total
        return self.shard_threshold, self.shard_count

    def _recovery_summary(self) -> str:
        return self.facts().recovery_summary

    def _recovery_status(self) -> TaskSectionStatus:
        if self.recovery_method == "recommended_shards":
            return "ready"
        return "warning"

    def _recovery_warnings(self) -> tuple[TaskIssue, ...]:
        if self.recovery_method == "single_phrase":
            return (
                TaskIssue(
                    code="BACKUP_SINGLE_RECOVERY_PHRASE",
                    message=("Keep this phrase safe. There are no recovery sheets if you lose it."),
                    severity="warning",
                    section="recovery",
                ),
            )
        if self.recovery_method == "custom_shards":
            return (
                TaskIssue(
                    code="BACKUP_CUSTOM_RECOVERY_QUORUM",
                    message=f"Keep at least {self.shard_threshold} of the {self.shard_count} "
                    "recovery sheets.",
                    severity="warning",
                    section="recovery",
                ),
            )
        return ()

    def _signing_review_note(self) -> str:
        if self.signing_key_mode == "sharded":
            return "Separate signing-key recovery sheets will be created."
        if self.signing_key_mode == "embedded":
            return "The signing key will be embedded in the backup documents."
        return "Signing-key recovery follows the configured backup policy."

    def _advanced_summary(self) -> str:
        parts: list[str] = []
        if self.base_dir is not None:
            parts.append(f"base folder {display_path(self.base_dir)}")
        if self.passphrase is not None:
            parts.append("custom passphrase")
        elif self.passphrase_words is not None:
            parts.append(f"{self.passphrase_words} generated words")
        parts.append(self.facts().signing_summary)
        if self.qr_chunk_size is not None:
            parts.append(f"QR {self.qr_chunk_size} bytes")
        return ", ".join(parts)

    def _advanced_warnings(self) -> tuple[TaskIssue, ...]:
        return qr_density_warnings(self.qr_chunk_size, "BACKUP_CUSTOM_QR_DENSITY")

    def _advanced_issues(self) -> list[TaskIssue]:
        issues: list[TaskIssue] = []
        has_signing_threshold = self.signing_key_shard_threshold is not None
        has_signing_count = self.signing_key_shard_count is not None
        if has_signing_threshold != has_signing_count:
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE",
                    message="Set both required and total key-sheet counts.",
                    severity="error",
                    section="advanced",
                )
            )
        if (has_signing_threshold or has_signing_count) and self.signing_key_mode != "sharded":
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_MODE_REQUIRED",
                    message="Choose separate key sheets before setting their quorum.",
                    severity="error",
                    section="advanced",
                )
            )
        if self.signing_key_mode == "sharded" and self.recovery_method == "single_phrase":
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS",
                    message="Separate key sheets require recovery sheets.",
                    severity="error",
                    section="recovery",
                )
            )
        return issues


def _full_path(path: Path | None) -> Path | None:
    return None if path is None else file_scan.absolute_path(path)


def passphrase_problem(value: str) -> str | None:
    """Tell why nothing can be locked or opened with this passphrase. None when it can.

    A backup that prints its passphrase asks for more: see ``set_own_passphrase``.
    """

    if not value:
        return "Type a passphrase first."
    if not _can_be_encoded(value):
        return "This passphrase has a character that can't be used."
    return None


def _can_be_encoded(text: str) -> bool:
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def _refused(message: str, section: str) -> TaskIssue:
    return TaskIssue(code="BACKUP_CHOICE_REFUSED", message=message, section=section)


def _step_row(
    key: str,
    label: str,
    value: str,
    steps: Mapping[str, ChoiceSteps],
    *,
    changed: bool,
    hint: str | None = None,
) -> ChoiceRow:
    return ChoiceRow(
        key=key,
        label=label,
        value=value,
        hint=hint,
        changed=changed,
        can_go_down=steps[key].can_go(-1),
        can_go_up=steps[key].can_go(1),
    )


def _saved_number(settings: SettingsTaskState, key: str, usual: int) -> int:
    value = settings.setting_value(key)
    return value if isinstance(value, int) and value > 0 else usual


def _saved_density(settings: SettingsTaskState) -> int:
    return _saved_number(settings, "qr_chunk_size", DEFAULT_CHUNK_SIZE)


def _started_quorum(settings: SettingsTaskState) -> SheetQuorum:
    return SheetQuorum(
        required=_saved_number(settings, "backup_shard_threshold", RECOMMENDED_RECOVERY.required),
        total=_saved_number(settings, "backup_shard_count", RECOMMENDED_RECOVERY.total),
    )


def _folder_name(folder: Path) -> str:
    return shown_text(folder.name or str(folder))


def lost_sheets_warning(recovery: SheetQuorum | None, *, own_passphrase: bool) -> str:
    """Say how much of the paper can be lost before the backup is lost with it."""

    if recovery is None:
        lost = "the recovery guide"
    elif recovery.total == 1:
        lost = "the sheet"
    elif recovery.required == 1:
        lost = f"all {recovery.total} sheets"
    else:
        lost = f"{recovery.total - recovery.required + 1} of the {recovery.total} sheets"
    if own_passphrase:
        return f"Lose {lost} and only your own passphrase opens this backup."
    return f"Lose {lost} and nobody can open this backup again."


_PdfLook = Literal["there", "gone", "unknown"]


def _created_documents(
    result: GeneratedBackupOutputs, output_paths: tuple[Path, ...]
) -> tuple[CreatedDocument, ...]:
    """Name the saved PDFs in the order they were made, without those that are gone.

    When one can't be looked at, none is said to be gone: the drive may be going away, and then the
    others only look gone. The pages are counted when every PDF is there.
    """

    kinds: tuple[tuple[DocumentKind, tuple[Path, ...]], ...] = (
        ("backup", (result.qr_path,)),
        ("guide", (result.recovery_path,)),
        ("inventory", () if result.kit_index_path is None else (Path(result.kit_index_path),)),
        ("sheet", result.shard_paths),
        ("signing_sheet", result.signing_key_shard_paths),
    )
    looks = {path: _look_at_pdf(path) for path in output_paths}
    gone = {path for path, look in looks.items() if look == "gone"}
    if "unknown" in looks.values():
        gone, pages = set(), {}
    else:
        pages = {} if gone else _count_pages(output_paths)
    return tuple(
        CreatedDocument(path=path, kind=kind, pages=pages.get(path))
        for kind, paths in kinds
        for path in paths
        if path not in gone
    )


def _look_at_pdf(path: Path) -> _PdfLook:
    """Whether a saved PDF is still there.

    ``Path.is_file`` can't tell: from Python 3.14 on it also answers False when the disk refuses.
    """

    try:
        return "there" if stat.S_ISREG(path.stat().st_mode) else "gone"
    except (FileNotFoundError, NotADirectoryError):
        return "gone"
    except (OSError, ValueError):
        return "unknown"


def _count_pages(paths: tuple[Path, ...]) -> dict[Path, int]:
    """Count the pages up to the first PDF that can't be read.

    The backup is saved by now, and good without the numbers.
    """

    pages: dict[Path, int] = {}
    with suppress(OSError, ValueError, PdfReadError):
        for path in paths:
            pages[path] = len(PdfReader(path).pages)
    return pages


def _created_document_details(
    documents: tuple[CreatedDocument, ...], doc_hash: bytes | None
) -> tuple[TaskResultDetail, ...]:
    """Report generated identity and page counts available from the created PDFs."""

    identity = (
        (TaskResultDetail(key="doc_hash", label="Full fingerprint", value=doc_hash.hex()),)
        if doc_hash is not None
        else ()
    )
    backup_pages = next((made.pages for made in documents if made.kind == "backup"), None)
    counted = [made.pages for made in documents if made.pages is not None]
    if backup_pages is None or len(counted) < len(documents):
        return identity
    return (
        *identity,
        TaskResultDetail(key="backup_pages", label="Backup pages", value=backup_pages),
        TaskResultDetail(key="printed_pages", label="Total printed pages", value=sum(counted)),
        TaskResultDetail(key="documents", label="PDF documents", value=len(documents)),
    )
