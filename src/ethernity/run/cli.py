from __future__ import annotations

from pathlib import Path

import click

from ethernity.run.command_registry import RUN_COMMANDS
from ethernity.run.context import bind_config_path
from ethernity.run.output import configure_output
from ethernity.tasks.saved_defaults import load_saved_settings

_HELP_SETTINGS = {"help_option_names": ["-h", "--help"]}


@click.group(context_settings=_HELP_SETTINGS)
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Use this configuration file.",
)
@click.option(
    "--quiet",
    is_flag=True,
    help="Skip the review tables when running a task. Also on when saved in Settings.",
)
@click.option(
    "--no-color",
    is_flag=True,
    help="Print without color. Also on when saved in Settings.",
)
@click.pass_context
def cli(ctx: click.Context, config_path: Path | None, quiet: bool, no_color: bool) -> None:
    """Run scriptable Ethernity tasks."""

    bind_config_path(ctx, config_path)
    saved_quiet, saved_no_color = _saved_output_preferences(config_path)
    configure_output(quiet=quiet or saved_quiet, no_color=no_color or saved_no_color)


def _saved_output_preferences(config_path: Path | None) -> tuple[bool, bool]:
    """Return the saved quiet and no-color settings.

    An unusable config file is reported by the command that needs it, so it only means "no saved
    preference" here; otherwise it would also break ``--help``.
    """

    try:
        settings = load_saved_settings(config_path)
    except (ValueError, OSError):
        return False, False
    return (
        settings.setting_value("ui_quiet") is True,
        settings.setting_value("ui_no_color") is True,
    )


for command in RUN_COMMANDS:
    cli.add_command(command)


def main() -> None:
    cli()


__all__ = ["cli", "main"]
