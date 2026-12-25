"""What the user has put into tasks that are not finished, and which tasks are still untouched."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ethernity.tasks.file_summary import format_count
from ethernity.tasks.saved_defaults import changed_fields
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import TaskKey, TaskState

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


@runtime_checkable
class SaysWhatItHolds(Protocol):
    """A task that has its own words for what is in it."""

    def held_words(self) -> tuple[str, ...]: ...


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


def is_untouched(state: TaskState, defaults: SettingsTaskState) -> bool:
    """Tell whether a task is as it started, so that it can follow a changed setting."""

    if isinstance(state, SettingsTaskState):
        return not state.save_pending
    return not changed_fields(state, defaults)


def _things(state: TaskState, touched: set[str]) -> tuple[str, ...]:
    if not touched:
        return ()
    if isinstance(state, SaysWhatItHolds):
        things = state.held_words()
    else:
        things = _usual_things(state, touched)
    return things or ("changed choices",)


def _usual_things(state: TaskState, touched: set[str]) -> tuple[str, ...]:
    things = []
    if touched & _OPENED_BACKUP:
        things.append("an opened backup")
    if touched & _LOADED_SHEETS:
        things.append("loaded recovery sheets")
    for name, noun in (("input_dirs", "new folder"), ("input_paths", "new file")):
        if name in touched:
            things.append(format_count(len(getattr(state, name)), noun))
    if "passphrase" in touched:
        things.append("a typed passphrase")
    return tuple(things)


__all__ = [
    "HeldWork",
    "SaysWhatItHolds",
    "held_work",
    "is_untouched",
]
