#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.run.context import RunContext

console = Console()
NO_COLOR_FROM_ENVIRONMENT = console.no_color


def selected_paths_summary(
    *,
    input_paths: Sequence[Path],
    input_dirs: Sequence[Path],
    base_dir: Path | None,
    empty_label: str,
) -> str:
    count = len(input_paths) + len(input_dirs)
    if not count:
        return empty_label
    selected = format_count(count, "path" if input_dirs else "file")
    size = _direct_file_size(input_paths, input_dirs)
    amount = "size available after backup planning" if size is None else format_count(size, "byte")
    base = display_path(base_dir) if base_dir is not None else "automatic"
    return f"{selected} selected; {amount}; base folder: {base}"


def _direct_file_size(input_paths: Sequence[Path], input_dirs: Sequence[Path]) -> int | None:
    if input_dirs:
        return None
    total = 0
    for path in input_paths:
        try:
            if not path.is_file():
                return None
            total += path.stat().st_size
        except OSError:
            return None
    return total


def _table(columns: tuple[str, ...], rows: Iterable[tuple[str, ...]]) -> None:
    table = Table(*columns, show_lines=False)
    for row in rows:
        table.add_row(*row)
    console.print(table)


@click.pass_obj
def confirm(
    run: RunContext,
    *,
    preview: bool,
    yes: bool,
    job: str,
    sections: Iterable[tuple[str, str, str]],
    issues: tuple[TaskIssue, ...],
    title: str,
    items: Iterable[tuple[str, str]],
    warnings: tuple[TaskIssue, ...],
) -> bool:
    """Print the review and return whether the command may proceed. Always show warnings."""

    blocked = any(issue.severity == "error" for issue in issues)
    show = preview or blocked or not run.quiet
    if show:
        _table(("Section", "Status", "Summary"), sections)
    for issue in issues:
        style = "yellow" if issue.severity == "warning" else "red"
        console.print(f"[{style}]{issue.message}[/{style}]")
    if show:
        _table((title, "Detail"), items)
    for warning in warnings:
        console.print(f"[yellow]{warning.message}[/yellow]")

    if blocked:
        raise click.ClickException(f"{job} is not ready.")
    if preview:
        return False
    if not yes:
        raise click.ClickException("Use --preview to inspect the task or --yes to execute.")
    return True


def print_result(
    message: str,
    paths: tuple[Path, ...],
    next_steps: tuple[str, ...],
    *,
    details: Sequence[tuple[str, str]] = (),
    style: str = "green",
) -> None:
    console.print(f"[{style}]{message}[/{style}]")
    if details:
        _table(("Result", "Value"), details)
    if paths:
        _table(("Written files",), ((str(path),) for path in paths))
    for step in next_steps:
        console.print(f"[yellow]{step}[/yellow]")
