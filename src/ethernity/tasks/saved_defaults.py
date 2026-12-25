"""Fill task fields the user has not set from saved settings.

The Textual app and ``ethernity run`` both resolve their defaults here, so a saved setting means
the same thing in either one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Protocol, TypeVar, cast, runtime_checkable

from pydantic import BaseModel, ValidationError

from ethernity.config import get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_facts import RECOMMENDED_RECOVERY
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.settings import SettingsTaskState

TaskStateModel = TypeVar("TaskStateModel", bound=BaseModel)

# Fields that are checked against each other, so a task takes over all of them or none.
_CHECKED_TOGETHER = (
    frozenset({"recovery_method", "shard_threshold", "shard_count"}),
    frozenset({"signing_key_mode", "signing_key_shard_threshold", "signing_key_shard_count"}),
    frozenset({"paper_size", "design"}),
)


@runtime_checkable
class ComparesItsChoices(Protocol):
    """A task that can store one choice in two ways, and so has its own way to compare them."""

    def comparable_values(self, settings: SettingsTaskState) -> dict[str, object]: ...


def load_saved_settings(config_path: Path | None = None) -> SettingsTaskState:
    """Read saved settings, refusing a config file that cannot be used as written."""

    snapshot = get_config_snapshot(config_path)
    if snapshot.status != "valid":
        reasons = "; ".join(str(error.get("message", "")) for error in snapshot.errors)
        raise ValueError(f"config file {snapshot.path} is not usable: {reasons}")
    return SettingsTaskState.from_snapshot(snapshot, config_path=config_path)


def load_saved_settings_or_problem(
    config_path: Path | None = None,
) -> tuple[SettingsTaskState, TaskIssue | None]:
    """Read saved settings. When the file can't be used, return the built-in ones and say so."""

    try:
        return load_saved_settings(config_path), None
    except (OSError, RuntimeError, ValueError):
        built_in = get_config_snapshot(DEFAULT_CONFIG_PATH)
    return (
        # Keeps the path of the broken file: that is where changed settings are saved.
        SettingsTaskState.from_snapshot(built_in, config_path=config_path),
        TaskIssue(
            code="SETTINGS_FILE_UNUSABLE",
            message="Your settings file can't be used. You see the built-in settings instead.",
            severity="warning",
            section="settings",
        ),
    )


def saved_default_values(
    state_type: type[BaseModel],
    settings: SettingsTaskState,
) -> dict[str, object]:
    """Return the field values that saved settings supply for one task."""

    resolver = _SAVED_DEFAULTS.get(state_type)
    return {} if resolver is None else resolver(settings)


def with_saved_defaults(state: TaskStateModel, settings: SettingsTaskState) -> TaskStateModel:
    """Fill the fields of an existing state that nobody has set explicitly."""

    return _with_inherited(state, saved_default_values(type(state), settings))


def follow_saved_settings(
    state: TaskStateModel, before: SettingsTaskState, after: SettingsTaskState
) -> TaskStateModel:
    """Return the state that goes on under changed settings.

    ``before`` are the settings the state was made under. ``after`` must be settings that
    ``validate_task()`` accepts: a ValidationError is raised when they contradict themselves, such
    as more sheets needed than there are. A task that is as it started becomes a new
    one. In any other the fields that the user set stay, and the rest follows, except where the new
    settings do not go together with what the user set.

    The result is another object without the private data of the old one, such as an estimate or an
    opened backup. The settings themselves are returned as they are.
    """

    values = saved_default_values(type(state), after)
    if not values:
        return state
    if not changed_fields(state, before):
        return state_from_saved_defaults(type(state), {}, after)
    for together in _checked_together(values):
        with suppress(ValidationError):
            state = _with_inherited(state, together)
    return state


def changed_fields(state: BaseModel, settings: SettingsTaskState) -> set[str]:
    """Name the fields that the user filled in and that differ from a new task."""

    fresh = state_from_saved_defaults(type(state), {}, settings)
    # These can differ only because the settings changed after the task started.
    inherited = saved_default_values(type(state), settings).keys() - state.model_fields_set
    fresh_values = _comparable_values(fresh, settings)
    return {
        name
        for name, value in _comparable_values(state, settings).items()
        if name not in inherited and value != fresh_values[name]
    }


def _comparable_values(state: BaseModel, settings: SettingsTaskState) -> dict[str, object]:
    if isinstance(state, ComparesItsChoices):
        return state.comparable_values(settings)
    return {name: getattr(state, name) for name in type(state).model_fields}


def _checked_together(values: Mapping[str, object]) -> Iterator[dict[str, object]]:
    """Split saved values into the smallest parts that a task can take over on their own."""

    alone = values.keys() - frozenset().union(*_CHECKED_TOGETHER)
    for fields in (*_CHECKED_TOGETHER, *({name} for name in alone)):
        together = {name: values[name] for name in fields & values.keys()}
        if together:
            yield together


def _with_inherited(state: TaskStateModel, values: Mapping[str, object]) -> TaskStateModel:
    explicit_fields = set(state.model_fields_set)
    inherited_values = {
        field: value for field, value in values.items() if field not in explicit_fields
    }
    if not inherited_values:
        return state

    resolved_values = state.model_dump(mode="python")
    resolved_values.update(inherited_values)
    return _validated_state(type(state), resolved_values, explicit_fields)


def state_from_saved_defaults(
    state_type: type[TaskStateModel],
    explicit_values: Mapping[str, object],
    settings: SettingsTaskState,
) -> TaskStateModel:
    """Build a state from explicit values, taking everything else from saved settings.

    Explicit and saved values are validated together, so an explicit threshold is checked
    against the saved count rather than against the built-in one.
    """

    values = saved_default_values(state_type, settings)
    values.update(explicit_values)
    return _validated_state(state_type, values, set(explicit_values))


def _validated_state(
    state_type: type[TaskStateModel],
    values: Mapping[str, object],
    explicit_fields: set[str],
) -> TaskStateModel:
    state = cast(TaskStateModel, state_type.model_validate(values))

    # Inherited values stay eligible for future settings changes. Any later assignment is added
    # to this set by Pydantic and becomes an explicit override.
    state.model_fields_set.clear()
    state.model_fields_set.update(explicit_fields)
    return state


def _backup_values(settings: SettingsTaskState) -> dict[str, object]:
    threshold = _positive_int(settings.setting_value("backup_shard_threshold"), fallback=2)
    count = _positive_int(settings.setting_value("backup_shard_count"), fallback=3)
    return {
        "config_path": settings.config_path,
        "base_dir": settings.path_value("backup_base_dir"),
        "output_dir": settings.path_value("backup_output_dir"),
        "recovery_method": (
            "recommended_shards"
            if (threshold, count) == (RECOMMENDED_RECOVERY.required, RECOMMENDED_RECOVERY.total)
            else "custom_shards"
        ),
        "shard_threshold": threshold,
        "shard_count": count,
        "signing_key_mode": settings.setting_value("backup_signing_key_mode") or "embedded",
        "signing_key_shard_threshold": _optional_positive_int(
            settings.setting_value("backup_signing_key_shard_threshold")
        ),
        "signing_key_shard_count": _optional_positive_int(
            settings.setting_value("backup_signing_key_shard_count")
        ),
        "paper_size": settings.paper_size,
        "design": settings.design,
    }


def _restore_values(settings: SettingsTaskState) -> dict[str, object]:
    return {
        "config_path": settings.config_path,
        "output_path": settings.path_value("recover_output"),
    }


def _add_files_values(settings: SettingsTaskState) -> dict[str, object]:
    return {
        "base_dir": settings.path_value("add_files_base_dir"),
        **_page_style_values(settings),
    }


def _page_style_values(settings: SettingsTaskState) -> dict[str, object]:
    return {
        "config_path": settings.config_path,
        "paper_size": settings.paper_size,
        "design": settings.design,
    }


def _positive_int(value: object, *, fallback: int) -> int:
    resolved = _optional_positive_int(value)
    return fallback if resolved is None else resolved


def _optional_positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


_SAVED_DEFAULTS: dict[type[BaseModel], Callable[[SettingsTaskState], dict[str, object]]] = {
    BackupTaskState: _backup_values,
    RestoreTaskState: _restore_values,
    AddFilesTaskState: _add_files_values,
    RebuildTaskState: _page_style_values,
    ReplaceRecoveryDocsTaskState: _page_style_values,
    PrintKitTaskState: _page_style_values,
}

__all__ = [
    "ComparesItsChoices",
    "changed_fields",
    "follow_saved_settings",
    "load_saved_settings",
    "load_saved_settings_or_problem",
    "saved_default_values",
    "state_from_saved_defaults",
    "with_saved_defaults",
]
