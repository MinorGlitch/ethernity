from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ethernity.app.desk.defaults import follow_saved_settings
from ethernity.app.desk.opening.backup_snapshot import OpenTask
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.defaults import state_from_saved_defaults
from ethernity.jobs.shared.recovery.source_assessment import RecoveryTaskState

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
class TaskModels:
    """What the user has entered so far, one model for each task, in the order Home lists them."""

    backup: BackupRequest
    restore: RestoreRequest
    add_files: AddFilesRequest
    replace_recovery_docs: ReplacementRecoveryRequest
    rebuild: RebuildRequest
    kit: KitRequest
    settings: SettingsTaskState

    @classmethod
    def fresh(cls, settings: SettingsTaskState) -> TaskModels:
        """Start every task from the saved settings."""

        values, path = settings.values, settings.config_path
        return cls(
            state_from_saved_defaults(BackupRequest, {}, values, path),
            state_from_saved_defaults(RestoreRequest, {}, values, path),
            state_from_saved_defaults(AddFilesRequest, {}, values, path),
            state_from_saved_defaults(ReplacementRecoveryRequest, {}, values, path),
            state_from_saved_defaults(RebuildRequest, {}, values, path),
            state_from_saved_defaults(KitRequest, {}, values, path),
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
            fresh = state_from_saved_defaults(
                type(request), {}, self.settings.values, self.settings.config_path
            )
            setattr(self, task, fresh)

    def for_open_backup(self, task: OpenTask) -> RecoveryTaskState:
        """The request of the current tab in Open backup."""

        if task == "restore":
            return self.restore
        if task == "add_files":
            return self.add_files
        if task == "rebuild":
            return self.rebuild
        return self.replace_recovery_docs
