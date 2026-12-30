from __future__ import annotations

from pathlib import Path
from typing import cast

import click

from ethernity.jobs.shared.defaults import load_saved_settings
from ethernity.run import output
from ethernity.run.command_registry import RUN_COMMANDS
from ethernity.run.context import RunContext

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

    try:
        settings = load_saved_settings(config_path)
    except (ValueError, OSError) as exc:
        # Only commands that need the settings should fail. Help must still work.
        settings = exc
    else:
        ui = cast(dict[str, object], settings.values["ui"])
        quiet = quiet or ui["quiet"] is True
        no_color = no_color or ui["no_color"] is True
    ctx.obj = RunContext(config_path, settings, quiet)
    output.console.no_color = no_color or output.NO_COLOR_FROM_ENVIRONMENT


for command in RUN_COMMANDS:
    cli.add_command(command)


def main() -> None:
    cli()


__all__ = ["cli", "main"]
