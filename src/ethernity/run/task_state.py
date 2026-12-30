"""Build task state for a scriptable command from its options and the saved settings."""

from __future__ import annotations

from typing import TypeVar

import click
from pydantic import BaseModel, ValidationError

from ethernity.run.context import current_config_path
from ethernity.tasks.saved_defaults import load_saved_settings, state_from_saved_defaults

TaskStateModel = TypeVar("TaskStateModel", bound=BaseModel)


def saved_task_state(
    ctx: click.Context,
    state_type: type[TaskStateModel],
    **options: object,
) -> TaskStateModel:
    """Return task state where omitted options fall back to the saved settings.

    An option left at ``None`` was not passed on the command line. The saved setting fills it
    when there is one, and the task's own default applies otherwise.
    """

    config_path = current_config_path(ctx)
    explicit_values = {name: value for name, value in options.items() if value is not None}
    explicit_values["config_path"] = config_path
    try:
        settings = load_saved_settings(config_path)
        return state_from_saved_defaults(state_type, explicit_values, settings)
    except ValidationError as exc:
        raise click.ClickException(validation_summary(exc)) from exc
    except (ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc


def validation_summary(error: ValidationError) -> str:
    """Return the refusals of a task state in one line, without the values that were given."""

    messages = [str(item["msg"]).removeprefix("Value error, ") for item in error.errors()]
    return "; ".join(dict.fromkeys(messages))


__all__ = ["saved_task_state", "validation_summary"]
