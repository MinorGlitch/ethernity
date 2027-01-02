"""Passphrase options for scriptable commands.

A passphrase passed as an option value is stored in shell history and shown in the process list,
so every command that takes one can also read it from a file or from stdin.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import click

Command = TypeVar("Command", bound=Callable[..., object])

_STDIN = "-"
_PASSPHRASE_FILE_PARAMETER = "passphrase_file"


def passphrase_options(purpose: str) -> Callable[[Command], Command]:
    """Add ``--passphrase`` and ``--passphrase-file`` to a command."""

    def decorate(command: Command) -> Command:
        command = click.option(
            "--passphrase-file",
            _PASSPHRASE_FILE_PARAMETER,
            type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
            help="Read the passphrase from the single line in this file, or from stdin with '-'.",
        )(command)
        return click.option(
            "--passphrase",
            help=(
                f"{purpose} The value is visible in shell history and the process list; "
                "prefer --passphrase-file."
            ),
        )(command)

    return decorate


def resolve_passphrase(
    ctx: click.Context,
    passphrase: str | None,
    passphrase_file: Path | None,
) -> str | None:
    """Return the passphrase the caller supplied, or None when they supplied none."""

    if passphrase_file is None:
        return passphrase
    if passphrase is not None:
        raise click.UsageError("Use either --passphrase or --passphrase-file, not both.")

    if str(passphrase_file) == _STDIN:
        if _stdin_is_another_input(ctx):
            raise click.UsageError("Stdin cannot supply both the passphrase and another input.")
        return _single_line(sys.stdin.read(), source="stdin")
    try:
        text = passphrase_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise click.ClickException(f"Cannot read the passphrase file: {exc}") from exc
    return _single_line(text, source="the passphrase file")


def _single_line(text: str, *, source: str) -> str:
    line = text.removesuffix("\n").removesuffix("\r")
    if not line:
        raise click.ClickException(f"No passphrase found in {source}.")
    if "\n" in line or "\r" in line:
        raise click.ClickException(f"Expected a single-line passphrase in {source}.")
    return line


def _stdin_is_another_input(ctx: click.Context) -> bool:
    for name, value in ctx.params.items():
        if name == _PASSPHRASE_FILE_PARAMETER:
            continue
        candidates = value if isinstance(value, tuple) else (value,)
        if any(isinstance(item, Path) and str(item) == _STDIN for item in candidates):
            return True
    return False


__all__ = ["passphrase_options", "resolve_passphrase"]
