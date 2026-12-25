"""Resolved backup choices shared by previews, workspaces, and final review."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ethernity.tasks.file_summary import format_count

RecoveryMethod = Literal["recommended_shards", "single_phrase", "custom_shards"]
SigningKeyMode = Literal["embedded", "sharded"]


@dataclass(frozen=True, slots=True)
class SheetQuorum:
    required: int
    total: int

    @property
    def summary(self) -> str:
        return f"{self.total} sheets; any {self.required} can restore"


RECOMMENDED_RECOVERY = SheetQuorum(required=2, total=3)
# What the first setup offers. Settings and every new backup take other numbers too.
SUGGESTED_RECOVERY = (RECOMMENDED_RECOVERY, SheetQuorum(required=3, total=5))


@dataclass(frozen=True, slots=True)
class BackupDocument:
    label: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class BackupFacts:
    recovery_method: RecoveryMethod
    recovery: SheetQuorum | None
    signing_key_mode: SigningKeyMode | None
    signing_quorum: SheetQuorum
    include_inventory: bool

    @property
    def recovery_summary(self) -> str:
        if self.recovery is None:
            return "One recovery phrase"
        if self.recovery_method == "recommended_shards":
            return (
                f"{self.recovery.total} recovery sheets; "
                f"any {self.recovery.required} can restore (recommended)"
            )
        return self.recovery.summary

    @property
    def signing_recovery(self) -> SheetQuorum | None:
        if self.signing_key_mode == "sharded" and self.recovery is not None:
            return self.signing_quorum
        return None

    @property
    def signing_summary(self) -> str:
        if self.signing_key_mode == "sharded":
            quorum = self.signing_quorum
            return f"{quorum.total} key sheets; any {quorum.required} can recover the key"
        if self.signing_key_mode is None:
            return "From settings"
        return "Embedded in backup"

    @property
    def documents(self) -> tuple[BackupDocument, ...]:
        documents = [
            BackupDocument("Backup pages", "Contain your encrypted files"),
            BackupDocument("Recovery guide", "Instructions and a full text backup"),
        ]
        if self.recovery is None:
            documents.append(BackupDocument("One recovery phrase"))
        else:
            label = format_count(self.recovery.total, "recovery sheet")
            documents.append(
                BackupDocument(
                    label,
                    f"Any {self.recovery.required} unlock the backup",
                )
            )
        if self.signing_recovery is not None:
            quorum = self.signing_recovery
            label = format_count(quorum.total, "signing-key recovery sheet")
            documents.append(
                BackupDocument(
                    label,
                    f"Any {quorum.required} can recover the signing key",
                )
            )
        if self.include_inventory:
            documents.append(
                BackupDocument(
                    "Document inventory",
                    "Lists the printed kit",
                )
            )
        return tuple(documents)
