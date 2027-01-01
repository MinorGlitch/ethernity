from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.defaults import follow_saved_settings
from ethernity.app.desk.opening.backup_snapshot import OpenTask
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.defaults import request_from_saved_defaults
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery.source_assessment import RecoveryJobRequest

TaskKey = Literal[
    "backup",
    "restore",
    "add_files",
    "rebuild",
    "replace_recovery_docs",
    "kit",
    "settings",
]

JobRequest = (
    BackupRequest
    | RestoreRequest
    | AddFilesRequest
    | RebuildRequest
    | ReplacementRecoveryRequest
    | KitRequest
)
TaskState = JobRequest | SettingsTaskState


@dataclass(slots=True)
class ReplaceEdits:
    """Remember the chosen threshold while the user has selected too few sheets."""

    _needed: int | None = None

    def set_sheet_count(self, state: ReplacementRecoveryRequest, count: int) -> None:
        needed = self._needed or state.recovery_threshold
        state.set_recovery_quorum(min(needed, count), count)
        self._needed = needed if needed > count else None

    def set_needed(self, state: ReplacementRecoveryRequest, needed: int) -> None:
        state.set_recovery_quorum(needed, state.recovery_document_count)
        self._needed = None


@dataclass(slots=True)
class TaskModels:
    """What the user has entered so far, one model for each task, in the order Home lists them."""

    backup: BackupRequest
    restore: RestoreRequest
    add_files: AddFilesRequest
    replace_recovery_docs: ReplacementRecoveryRequest
    rebuild: RebuildRequest
    kit: KitRequest
    settings: SettingsTaskState
    backup_edits: BackupEdits = field(default_factory=BackupEdits, init=False)
    replace_edits: ReplaceEdits = field(default_factory=ReplaceEdits, init=False)

    @classmethod
    def fresh(cls, settings: SettingsTaskState) -> TaskModels:
        """Start every task from the saved settings."""

        values, path = settings.values, settings.config_path
        return cls(
            request_from_saved_defaults(BackupRequest, {}, values, path),
            request_from_saved_defaults(RestoreRequest, {}, values, path),
            request_from_saved_defaults(AddFilesRequest, {}, values, path),
            request_from_saved_defaults(ReplacementRecoveryRequest, {}, values, path),
            request_from_saved_defaults(RebuildRequest, {}, values, path),
            request_from_saved_defaults(KitRequest, {}, values, path),
            settings,
        )

    def by_key(self) -> dict[TaskKey, TaskState]:
        return {
            "backup": self.backup,
            "restore": self.restore,
            "add_files": self.add_files,
            "replace_recovery_docs": self.replace_recovery_docs,
            "rebuild": self.rebuild,
            "kit": self.kit,
            "settings": self.settings,
        }

    def apply_defaults(self, settings: SettingsTaskState) -> None:
        """Validate all requests before changing any of the live tasks."""

        updated = {
            key: follow_saved_settings(request, self.settings, settings)
            for key, request in self.by_key().items()
            if key != "settings"
        }
        for key, request in updated.items():
            setattr(self, key, request)
        self.settings = settings

    def reset(self, task: TaskKey) -> None:
        """Start the finished task again, keeping every other request in place."""

        if task != "settings":
            request = self.by_key()[task]
            fresh = request_from_saved_defaults(
                type(request), {}, self.settings.values, self.settings.config_path
            )
            setattr(self, task, fresh)
            if task == "backup":
                self.backup_edits = BackupEdits()
            elif task == "replace_recovery_docs":
                self.replace_edits = ReplaceEdits()

    def for_open_backup(self, task: OpenTask) -> RecoveryJobRequest:
        """The request of the current tab in Open backup."""

        if task == "restore":
            return self.restore
        if task == "add_files":
            return self.add_files
        if task == "rebuild":
            return self.rebuild
        return self.replace_recovery_docs
