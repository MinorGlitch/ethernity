"""What the user has put into tasks that are not finished, and which tasks are still untouched."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ethernity.app.desk.defaults import changed_fields
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskKey, TaskState
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.recovery.source_assessment import RecoveryJobRequest


@dataclass(frozen=True, slots=True)
class HeldWork:
    """What one task would lose. ``things`` has at least one, for example "8 marked files"."""

    task: TaskKey
    things: tuple[str, ...]

    @property
    def words(self) -> str:
        """All of them, for a place with room for that."""

        return ", ".join(self.things)


def held_work(
    states: Mapping[TaskKey, TaskState], defaults: SettingsTaskState
) -> tuple[HeldWork, ...]:
    """List the tasks that hold something the user would lose, in the order of ``states``.

    What came from the saved settings is not held. Reads nothing from the disk.
    """

    held = []
    for task, state in states.items():
        if isinstance(state, SettingsTaskState):
            things = ("unsaved settings",) if state.save_pending else ()
        else:
            things = _things(state, changed_fields(state, defaults))
        if things:
            held.append(HeldWork(task, things))
    return tuple(held)


def _things(state: TaskState, touched: set[str]) -> tuple[str, ...]:
    if not touched:
        return ()
    if isinstance(state, BackupRequest):
        words = _marked(state, "marked")
        if state.passphrase is not None:
            words.append("a typed passphrase")
        return tuple(words) or ("changed choices",)

    things = []
    if isinstance(state, RecoveryJobRequest):
        inputs = state.inputs
        if inputs.has_source or "backup_folder" in touched:
            things.append("an opened backup")
        if (
            inputs.recovery_documents
            or inputs.recovery_payload_files
            or "signing_key_recovery_payload_files" in touched
            or "signing_key_recovery_documents" in touched
        ):
            things.append("loaded shards")
        if isinstance(state, AddFilesRequest):
            things.extend(_marked(state, "new"))
        if inputs.passphrase is not None:
            things.append("a typed passphrase")
    return tuple(things) or ("changed choices",)


def _marked(request: BackupRequest | AddFilesRequest, prefix: str) -> list[str]:
    return [
        format_count(len(paths), f"{prefix} {noun}")
        for paths, noun in ((request.input_dirs, "folder"), (request.input_paths, "file"))
        if paths
    ]


__all__ = [
    "HeldWork",
    "held_work",
]
