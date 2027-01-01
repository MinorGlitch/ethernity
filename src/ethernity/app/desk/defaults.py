"""Keep choices that a person edited when applying newly saved defaults to open screens."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import suppress
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.qr_density import saved_density
from ethernity.config import get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs import defaults
from ethernity.jobs.backup.request import BackupRequest, full_path
from ethernity.jobs.defaults import (
    request_from_saved_defaults,
    saved_default_values,
    validated_request,
)
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.shared.issues import JobIssue

RequestModel = TypeVar("RequestModel", bound=BaseModel)

# Fields that are checked against each other, so a task takes over all of them or none.
_CHECKED_TOGETHER = (
    frozenset({"recovery_method", "shard_threshold", "shard_count"}),
    frozenset({"signing_key_mode", "signing_key_shard_threshold", "signing_key_shard_count"}),
    frozenset({"paper_size", "design"}),
)


def load_saved_settings(config_path: Path | None = None) -> SettingsTaskState:
    return SettingsTaskState.from_snapshot(
        defaults.load_saved_settings(config_path), config_path=config_path
    )


def load_saved_settings_or_problem(
    config_path: Path | None = None,
) -> tuple[SettingsTaskState, JobIssue | None]:
    """Read saved settings. When the file can't be used, return the built-in ones and say so."""

    try:
        return load_saved_settings(config_path), None
    except (OSError, RuntimeError, ValueError):
        built_in = get_config_snapshot(DEFAULT_CONFIG_PATH)
    return (
        # Keeps the path of the broken file: that is where changed settings are saved.
        SettingsTaskState.from_snapshot(built_in, config_path=config_path),
        JobIssue(
            code="SETTINGS_FILE_UNUSABLE",
            message="Your settings file can't be used. You see the built-in settings instead.",
            severity="warning",
            section="settings",
        ),
    )


def follow_saved_settings(
    state: RequestModel, before: SettingsTaskState, after: SettingsTaskState
) -> RequestModel:
    """Return the state that goes on under changed settings.

    ``before`` are the settings the state was made under. ``after`` must be settings that
    are usable: a ValidationError is raised when they contradict themselves, such
    as more sheets needed than there are. A task that is as it started becomes a new
    one. In any other the fields that the user set stay, and the rest follows, except where the new
    settings do not go together with what the user set.

    The result is another object without the private data of the old one, such as an estimate or an
    opened backup. The settings themselves are returned as they are.
    """

    values = saved_default_values(type(state), after.values, after.config_path)
    if not values:
        return state
    if not changed_fields(state, before):
        return request_from_saved_defaults(type(state), {}, after.values, after.config_path)
    followed = state
    for together in _checked_together(values):
        with suppress(ValidationError):
            followed = _with_inherited(followed, together)
    return followed


def changed_fields(state: BaseModel, settings: SettingsTaskState) -> set[str]:
    """Name the fields that the user filled in and that differ from a new task."""

    fresh = request_from_saved_defaults(type(state), {}, settings.values, settings.config_path)
    # These can differ only because the settings changed after the task started.
    inherited = (
        saved_default_values(type(state), settings.values, settings.config_path).keys()
        - state.model_fields_set
    )
    fresh_values = _comparable_values(fresh, settings)
    return {
        name
        for name, value in _comparable_values(state, settings).items()
        if name not in inherited and value != fresh_values[name]
    }


def _comparable_values(state: BaseModel, settings: SettingsTaskState) -> dict[str, object]:
    if isinstance(state, BackupRequest):
        # Compare effective choices even when one uses the saved value implicitly.
        signing = state.facts().signing_recovery
        return {
            **state.model_dump(exclude={"passphrase"}),
            "base_dir": full_path(state.base_dir),
            "output_dir": state.destination().parent,
            "passphrase": state.passphrase is not None,
            "passphrase_words": state.words_to_make,
            "qr_chunk_size": state.qr_chunk_size or saved_density(settings),
            "signing_key_shard_threshold": signing.required if signing else None,
            "signing_key_shard_count": signing.total if signing else None,
        }
    if isinstance(state, KitRequest):
        return state.comparable_values()
    return state.model_dump()


def _checked_together(values: Mapping[str, object]) -> Iterator[dict[str, object]]:
    """Split saved values into the smallest parts that a task can take over on their own."""

    alone = values.keys() - frozenset().union(*_CHECKED_TOGETHER)
    for fields in (*_CHECKED_TOGETHER, *({name} for name in alone)):
        together = {name: values[name] for name in fields & values.keys()}
        if together:
            yield together


def _with_inherited(state: RequestModel, values: Mapping[str, object]) -> RequestModel:
    explicit_fields = set(state.model_fields_set)
    inherited_values = {
        field: value for field, value in values.items() if field not in explicit_fields
    }
    if not inherited_values:
        return state

    resolved_values = state.model_dump(mode="python")
    resolved_values.update(inherited_values)
    return validated_request(type(state), resolved_values, explicit_fields)
