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

from dataclasses import dataclass
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from ethernity.crypto.passphrases import DEFAULT_PASSPHRASE_WORDS, MNEMONIC_WORD_COUNTS
from ethernity.jobs.shared.backup_facts import (
    RECOMMENDED_RECOVERY,
    BackupFacts,
    RecoveryMethod,
    SheetQuorum,
    SigningKeyMode,
)
from ethernity.jobs.shared.file_summary import absolute_path
from ethernity.jobs.shared.issues import (
    JobIssue,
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

    @property
    def words_to_make(self) -> int:
        """How many words a passphrase that is made for the user has."""

        return self.passphrase_words or DEFAULT_PASSPHRASE_WORDS

    def destination(self) -> BackupDestination:
        output = absolute_path(planned_backup_output(full_path(self.output_dir)))
        return BackupDestination(parent=output.parent, folder_name=output.name)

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

    def issues(self) -> tuple[JobIssue, ...]:
        issues: list[JobIssue] = []
        if not self.marked:
            issues.append(
                JobIssue(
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

    def warnings(self) -> tuple[JobIssue, ...]:
        return (
            *self._recovery_warnings(),
            *qr_density_warnings(self.qr_chunk_size, "BACKUP_CUSTOM_QR_DENSITY"),
        )

    def _recovery_warnings(self) -> tuple[JobIssue, ...]:
        if self.recovery_method == "single_phrase":
            return (
                JobIssue(
                    code="BACKUP_SINGLE_RECOVERY_PHRASE",
                    message=("Keep this phrase safe. There are no shards if you lose it."),
                    severity="warning",
                    section="recovery",
                ),
            )
        if self.recovery_method == "custom_shards":
            return (
                JobIssue(
                    code="BACKUP_CUSTOM_RECOVERY_QUORUM",
                    message=f"Keep at least {self.shard_threshold} of the {self.shard_count} "
                    "shards.",
                    severity="warning",
                    section="recovery",
                ),
            )
        return ()

    def advanced_issues(self) -> list[JobIssue]:
        issues: list[JobIssue] = []
        has_signing_threshold = self.signing_key_shard_threshold is not None
        has_signing_count = self.signing_key_shard_count is not None
        if has_signing_threshold != has_signing_count:
            issues.append(
                JobIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE",
                    message="Set both required and total key-shard counts.",
                    severity="error",
                    section="advanced",
                )
            )
        if (has_signing_threshold or has_signing_count) and self.signing_key_mode != "sharded":
            issues.append(
                JobIssue(
                    code="BACKUP_SIGNING_KEY_QUORUM_MODE_REQUIRED",
                    message="Choose separate key shards before setting their quorum.",
                    severity="error",
                    section="advanced",
                )
            )
        if self.signing_key_mode == "sharded" and self.recovery_method == "single_phrase":
            issues.append(
                JobIssue(
                    code="BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS",
                    message="Separate key shards require passphrase shards.",
                    severity="error",
                    section="recovery",
                )
            )
        return issues


def full_path(path: Path | None) -> Path | None:
    return None if path is None else absolute_path(path)
