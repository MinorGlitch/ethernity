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
from functools import cached_property
from pathlib import Path
from typing import Literal

from ethernity.jobs.shared.documents import CreatedDocument, saved_documents


@dataclass(frozen=True)
class BackupResult:
    doc_id: bytes
    qr_path: Path
    recovery_path: Path
    shard_paths: tuple[Path, ...]
    signing_key_shard_paths: tuple[Path, ...]
    kit_index_path: Path | None = None
    signing_key_preserved: bool | None = None
    doc_hash: bytes | None = None

    @property
    def output_paths(self) -> tuple[Path, ...]:
        documents = (
            self.qr_path,
            self.recovery_path,
            *self.shard_paths,
            *self.signing_key_shard_paths,
        )
        return documents if self.kit_index_path is None else (*documents, self.kit_index_path)

    @property
    def recovery_check_paths(self) -> tuple[Path, ...]:
        return self.qr_path, *self.shard_paths, *self.signing_key_shard_paths

    @cached_property
    def documents(self) -> tuple[CreatedDocument, ...]:
        """Read a new backup's PDFs once. Rebuild only reports file paths."""
        if self.signing_key_preserved is not None:
            return ()
        return saved_documents(
            self.output_paths,
            (
                ("backup", (self.qr_path,)),
                ("guide", (self.recovery_path,)),
                ("inventory", () if self.kit_index_path is None else (self.kit_index_path,)),
                ("sheet", self.shard_paths),
                ("signing_sheet", self.signing_key_shard_paths),
            ),
        )


RecoveryMethod = Literal["recommended_shards", "single_phrase", "custom_shards"]
SigningKeyMode = Literal["embedded", "sharded"]


@dataclass(frozen=True, slots=True)
class SheetQuorum:
    required: int
    total: int


RECOMMENDED_RECOVERY = SheetQuorum(required=2, total=3)
# What the first setup offers. Settings and every new backup take other numbers too.
SUGGESTED_RECOVERY = (RECOMMENDED_RECOVERY, SheetQuorum(required=3, total=5))


@dataclass(frozen=True, slots=True)
class BackupFacts:
    recovery_method: RecoveryMethod
    recovery: SheetQuorum | None
    signing_key_mode: SigningKeyMode | None
    signing_quorum: SheetQuorum
    include_inventory: bool

    @property
    def signing_recovery(self) -> SheetQuorum | None:
        if self.signing_key_mode == "sharded" and self.recovery is not None:
            return self.signing_quorum
        return None
