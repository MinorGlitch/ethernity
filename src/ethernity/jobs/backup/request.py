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
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.chunking import DEFAULT_CHUNK_SIZE
from ethernity.jobs.shared import file_scan
from ethernity.jobs.shared.backup_facts import (
    RECOMMENDED_RECOVERY,
    BackupFacts,
    RecoveryMethod,
    SheetQuorum,
    SigningKeyMode,
)
from ethernity.jobs.shared.issues import (
    TaskIssue,
    qr_density_warnings,
)
from ethernity.jobs.shared.output_checks import (
    backup_destination_issues,
    planned_backup_output,
)
from ethernity.jobs.shared.page_layout import ValidatedPaperSizeName, validate_backup_print_options
from ethernity.jobs.shared.quorum import (
    OptionalSigningDocumentCount,
    validate_required_shard_count,
)
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME
from ethernity.render.recovery_kit_index import supports_recovery_kit_index_style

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


@dataclass(frozen=True, slots=True)
class BackupDestination:
    """Where a backup is saved: a new folder inside ``parent``, which is always a full path."""

    parent: Path
    folder_name: str


class BackupRequest(BaseModel):
    """Files, recovery and print choices for a new backup."""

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
    def _validate_shards(self) -> BackupRequest:
        validate_backup_print_options(self.design, self.paper_size, self.qr_chunk_size)
        self._validate_passphrase_options()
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
            raise ValueError("shard threshold must be at least 1")
        if self.shard_count < self.shard_threshold:
            raise ValueError("shard count must be at least the threshold")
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

    def comparable_values(self, density: int = DEFAULT_CHUNK_SIZE) -> dict[str, object]:
        """Return the fields so that two backups with the same choices have the same values.

        Some choices can be stored in two ways: None for the usual or saved value, or the value
        itself. The density is the saved number of bytes per code.
        Of the passphrase it only says whether there is one.
        """

        signing = self.facts().signing_recovery
        return {
            **{name: getattr(self, name) for name in type(self).model_fields},
            "base_dir": full_path(self.base_dir),
            "output_dir": self.destination().parent,
            "passphrase": self.passphrase is not None,
            "passphrase_words": self.words_to_make,
            "qr_chunk_size": self.qr_chunk_size or density,
            "signing_key_shard_threshold": signing.required if signing else None,
            "signing_key_shard_count": signing.total if signing else None,
        }

    @property
    def words_to_make(self) -> int:
        """How many words a passphrase that is made for the user has."""

        return self.passphrase_words or DEFAULT_PASSPHRASE_WORDS

    def set_base_dir(self, folder: Path | None) -> None:
        """Store paths as seen from this folder. None goes back to the closest shared folder."""

        self.base_dir = full_path(folder)

    def destination(self) -> BackupDestination:
        output = file_scan.absolute_path(planned_backup_output(full_path(self.output_dir)))
        return BackupDestination(parent=output.parent, folder_name=output.name)

    def set_sheet_count(self, count: int) -> TaskIssue | None:
        """Choose how many recovery sheets to make, with 0 for none.

        Fewer sheets than needed lowers the number needed, until there are enough again. Without
        sheets the signing key goes in the backup, because its own sheets need these. It stays there
        whatever the saved settings say, and gets its own sheets back together with these.
        """

        if not 0 <= count <= MAX_SHARES:
            return _refused(f"Choose between 0 and {MAX_SHARES} shards.", "recovery")
        recovery = self.facts().recovery
        needed = self._needed_before or (recovery.required if recovery else self.shard_threshold)
        if count == 0:
            issue = self._store(
                _refused(
                    "Your own passphrase can't be printed as it is, so it needs shards.",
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
            return _refused("Without shards there is nothing to choose.", "recovery")
        if not 1 <= needed <= recovery.total:
            return _refused(f"Choose between 1 and {recovery.total} shards.", "recovery")
        issue = self._store_quorum(needed, recovery.total)
        if issue is None:
            self._needed_before = None
        return issue

    def _store_quorum(self, needed: int, count: int) -> TaskIssue | None:
        recommended = SheetQuorum(needed, count) == RECOMMENDED_RECOVERY
        return self._store(
            _refused("These shards can't be made.", "recovery"),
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
            "This passphrase has something in it that can't be printed. Change it, or make shards."
        )
        return self._store(_refused(message, "recovery"), passphrase=value, passphrase_words=None)

    def set_signing_key(self, mode: SigningKeyMode) -> TaskIssue | None:
        """Keep the signing key in the backup, or print it on sheets of its own.

        Its own sheets have the numbers they had before, or those of the recovery sheets.
        """

        if mode == "sharded" and self.facts().recovery is None:
            return _refused(
                "Own shards for the signing key need passphrase shards too.", "recovery"
            )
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
            _refused("These shards for the signing key can't be made.", "recovery"),
            signing_key_mode=mode,
            signing_key_shard_threshold=needed,
            signing_key_shard_count=count,
        )

    def set_signing_sheet_count(self, count: int) -> TaskIssue | None:
        needed = self._signing_needed_before or self.facts().signing_quorum.required
        issue = self._store_signing("sharded", min(needed, count), count)
        if issue is None:
            self._signing_needed_before = needed if needed > count else None
        return issue

    def set_signing_needed(self, needed: int) -> TaskIssue | None:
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

    def set_density(self, density: int | None) -> TaskIssue | None:
        return self._store(
            _refused("This density can't be used.", "advanced"), qr_chunk_size=density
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
        )

    def issues(self) -> tuple[TaskIssue, ...]:
        issues: list[TaskIssue] = []
        if not self.marked:
            issues.append(
                TaskIssue(
                    code="BACKUP_FILES_REQUIRED",
                    message="Choose at least one file or folder to back up.",
                    section="files",
                )
            )
        issues.extend(self.advanced_issues())
        issues.extend(backup_destination_issues(self.output_dir))
        return tuple(issues)

    def estimate_request(self) -> BackupRequest | None:
        """Return the inputs that affect print estimates, without recovery secrets."""

        if not self.marked:
            return None
        return BackupRequest(
            config_path=self.config_path,
            input_paths=tuple(self.input_paths),
            input_dirs=tuple(self.input_dirs),
            base_dir=self.base_dir,
            paper_size=self.paper_size,
            design=self.design,
            qr_chunk_size=self.qr_chunk_size,
            recovery_method="single_phrase",
        )

    def _shard_configuration(self) -> tuple[int | None, int | None]:
        if self.recovery_method == "single_phrase":
            return None, None
        if self.recovery_method == "recommended_shards":
            return RECOMMENDED_RECOVERY.required, RECOMMENDED_RECOVERY.total
        return self.shard_threshold, self.shard_count

    def warnings(self) -> tuple[TaskIssue, ...]:
        return (
            *self._recovery_warnings(),
            *qr_density_warnings(self.qr_chunk_size, "BACKUP_CUSTOM_QR_DENSITY"),
        )

    def _recovery_warnings(self) -> tuple[TaskIssue, ...]:
        if self.recovery_method == "single_phrase":
            return (
                TaskIssue(
                    code="BACKUP_SINGLE_RECOVERY_PHRASE",
                    message=("Keep this phrase safe. There are no shards if you lose it."),
                    severity="warning",
                    section="recovery",
                ),
            )
        if self.recovery_method == "custom_shards":
            return (
                TaskIssue(
                    code="BACKUP_CUSTOM_RECOVERY_QUORUM",
                    message=f"Keep at least {self.shard_threshold} of the {self.shard_count} "
                    "shards.",
                    severity="warning",
                    section="recovery",
                ),
            )
        return ()

    def advanced_issues(self) -> list[TaskIssue]:
        issues: list[TaskIssue] = []
        has_signing_threshold = self.signing_key_shard_threshold is not None
        has_signing_count = self.signing_key_shard_count is not None
        if has_signing_threshold != has_signing_count:
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE",
                    message="Set both required and total key-shard counts.",
                    severity="error",
                    section="advanced",
                )
            )
        if (has_signing_threshold or has_signing_count) and self.signing_key_mode != "sharded":
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_MODE_REQUIRED",
                    message="Choose separate key shards before setting their quorum.",
                    severity="error",
                    section="advanced",
                )
            )
        if self.signing_key_mode == "sharded" and self.recovery_method == "single_phrase":
            issues.append(
                TaskIssue(
                    code="BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS",
                    message="Separate key shards require passphrase shards.",
                    severity="error",
                    section="recovery",
                )
            )
        return issues


def full_path(path: Path | None) -> Path | None:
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
