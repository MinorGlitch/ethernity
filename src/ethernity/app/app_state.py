from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

from pydantic import BaseModel

from ethernity.app.workflow_registry import workflow_definition
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.saved_defaults import with_saved_defaults
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import TaskKey


def fresh_task_state(
    task: TaskKey,
    *,
    settings_config_path: Path | None = None,
) -> BaseModel:
    """Create fresh state from the workflow definition."""

    return workflow_definition(task).fresh_state(settings_config_path=settings_config_path)


@dataclass(slots=True)
class InitialTaskStates:
    backup: BackupTaskState
    restore: RestoreTaskState
    add_files: AddFilesTaskState
    rebuild: RebuildTaskState
    replace_recovery_docs: ReplaceRecoveryDocsTaskState
    kit: PrintKitTaskState
    settings: SettingsTaskState


def build_initial_task_states(
    *,
    backup_state: BackupTaskState | None,
    restore_state: RestoreTaskState | None,
    add_files_state: AddFilesTaskState | None,
    rebuild_state: RebuildTaskState | None,
    replace_recovery_docs_state: ReplaceRecoveryDocsTaskState | None,
    kit_state: PrintKitTaskState | None,
    settings_state: SettingsTaskState | None,
) -> InitialTaskStates:
    states = InitialTaskStates(
        backup=backup_state or cast(BackupTaskState, fresh_task_state("backup")),
        restore=restore_state or cast(RestoreTaskState, fresh_task_state("restore")),
        add_files=add_files_state or cast(AddFilesTaskState, fresh_task_state("add_files")),
        rebuild=rebuild_state or cast(RebuildTaskState, fresh_task_state("rebuild")),
        replace_recovery_docs=replace_recovery_docs_state
        or cast(
            ReplaceRecoveryDocsTaskState,
            fresh_task_state("replace_recovery_docs"),
        ),
        kit=kit_state or cast(PrintKitTaskState, fresh_task_state("kit")),
        settings=settings_state or cast(SettingsTaskState, fresh_task_state("settings")),
    )
    return apply_settings_defaults(states)


def apply_settings_defaults(states: InitialTaskStates) -> InitialTaskStates:
    """Resolve saved settings into workflow fields that the user has not edited."""

    settings = states.settings
    states.backup = with_saved_defaults(states.backup, settings)
    states.restore = with_saved_defaults(states.restore, settings)
    states.add_files = with_saved_defaults(states.add_files, settings)
    states.rebuild = with_saved_defaults(states.rebuild, settings)
    states.replace_recovery_docs = with_saved_defaults(states.replace_recovery_docs, settings)
    states.kit = with_saved_defaults(states.kit, settings)
    return states
