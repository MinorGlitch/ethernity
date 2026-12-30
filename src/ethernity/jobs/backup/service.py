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

"""Plan and create a new backup from the user's selected files."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ethernity.config import AppConfig
from ethernity.core.execution_control import cancellation_point
from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup import backup_config, run_backup
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.events import LoadedFiles, Phase, report
from ethernity.jobs.shared.file_inputs import InputFile, load_input_files
from ethernity.jobs.shared.issues import TaskValidationError
from ethernity.render.types import DocumentOrigin


@dataclass(frozen=True, slots=True)
class PreparedBackupRun:
    """The settings, plan and file contents shared by execution and diagnostics."""

    request: BackupRequest
    config: AppConfig
    plan: DocumentPlan
    input_files: tuple[InputFile, ...]
    input_origin: Literal["file", "directory", "mixed"]
    input_roots: tuple[str, ...]


def settled_backup_request(request: BackupRequest) -> tuple[AppConfig, DocumentPlan]:
    """Resolve the print settings without touching the selected files or output folder."""

    config = backup_config(
        request.config_path, request.paper_size, request.design, request.qr_chunk_size
    )
    facts = request.facts()
    recovery = facts.recovery
    signing = facts.signing_recovery
    return config, DocumentPlan(
        sealed=False,
        sharding=ShardingConfig(recovery.required, recovery.total) if recovery else None,
        signing_seed_mode=SigningSeedMode.SHARDED if signing else SigningSeedMode.EMBEDDED,
        signing_seed_sharding=ShardingConfig(signing.required, signing.total) if signing else None,
    )


def prepare_backup_run(request: BackupRequest, *, writing: bool = False) -> PreparedBackupRun:
    """Read the selected files. Diagnostics need no writable destination."""

    # A rejected assignment or model_copy(update=...) can leave unchecked values.
    request = BackupRequest.model_validate(request.model_dump(warnings=False), strict=True)
    issues = request.issues() if writing else request.advanced_issues()
    if issues:
        raise TaskValidationError(issues[0])

    report(Phase.CONFIGURATION)
    config, plan = settled_backup_request(request)
    report(Phase.INPUT)
    files, _, origin, roots = load_input_files(
        request.input_paths, request.input_dirs, request.base_dir, allow_stdin=True
    )
    report(LoadedFiles(tuple((item.relative_path, len(item.data)) for item in files)))
    return PreparedBackupRun(request, config, plan, tuple(files), origin, tuple(roots))


def create_backup(request: BackupRequest) -> BackupResult:
    prepared = prepare_backup_run(request, writing=True)
    cancellation_point()
    result = run_backup(
        input_files=prepared.input_files,
        output_dir=prepared.request.output_dir,
        input_origin=prepared.input_origin,
        input_roots=prepared.input_roots,
        plan=prepared.plan,
        passphrase=prepared.request.passphrase,
        passphrase_words=prepared.request.passphrase_words,
        config=prepared.config,
        render_origin=DocumentOrigin(kind="root_backup"),
    )
    # Inspect the saved files once in the worker, while the run still handles disk errors.
    _ = result.documents
    return result
