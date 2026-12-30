"""What the user has put into tasks that are not finished, and which tasks are still untouched."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ethernity.app.desk.defaults import changed_fields
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskKey, TaskState
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_summary import format_count

# Fields that every task names the same way. Whatever is not here is a choice.
_OPENED_BACKUP = {
    "source_paths",
    "backup_folder",
    "recovery_text",
    "recovery_text_file",
    "payloads_file",
}
_LOADED_SHEETS = {
    "recovery_documents",
    "recovery_payload_files",
    "signing_key_recovery_payload_files",
}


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
        words = [
            format_count(len(paths), noun)
            for paths, noun in (
                (state.input_dirs, "marked folder"),
                (state.input_paths, "marked file"),
            )
            if paths
        ]
        if state.passphrase is not None:
            words.append("a typed passphrase")
        return tuple(words) or ("changed choices",)

    things = []
    if touched & _OPENED_BACKUP:
        things.append("an opened backup")
    if touched & _LOADED_SHEETS:
        things.append("loaded shards")
    for name, noun in (("input_dirs", "new folder"), ("input_paths", "new file")):
        if name in touched:
            things.append(format_count(len(getattr(state, name)), noun))
    if "passphrase" in touched:
        things.append("a typed passphrase")
    return tuple(things) or ("changed choices",)


__all__ = [
    "HeldWork",
    "held_work",
]
