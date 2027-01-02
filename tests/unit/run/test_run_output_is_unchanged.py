"""``ethernity run`` prints exactly what it printed before the new frontend was built.

The desk shares jobs with the scriptable commands, so a change made for a
screen can change a command by accident. ``run_output_is_unchanged.txt`` holds the recorded output:
the help, a preview and a refusal of every command. Do not refresh it to make this test pass. Edit
it by hand, and only when a command is meant to print something else.

Every command runs in an empty folder with relative paths, so the output names nothing of the
machine it ran on. ``tests/integration/test_run_output_real.py`` covers commands that write files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from ethernity.run import output
from ethernity.run.cli import cli
from ethernity.run.command_registry import RUN_COMMANDS
from tests import TEST_ROOT

RECORDED_OUTPUT = TEST_ROOT / "unit" / "run_output_is_unchanged.txt"
TERMINAL_WIDTH = 120
HELP_WIDTH = 78  # What Click uses in a terminal of 80 columns or more.
COMMAND_NAMES = [command.name for command in RUN_COMMANDS]

entries = re.split(r"^\$ ethernity run ", RECORDED_OUTPUT.read_text(encoding="utf-8"), flags=re.M)[
    1:
]
RECORDS = dict(entry.split("\n", 1) for entry in entries)
assert len(RECORDS) == len(entries), "Duplicate recorded command"


@pytest.fixture(autouse=True)
def _same_terminal_everywhere(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run in a new folder, with built-in settings and a plain terminal of a fixed width."""

    working_folder = tmp_path / "work"
    working_folder.mkdir()
    (working_folder / "secret.txt").write_bytes(b"secret\n")
    monkeypatch.chdir(working_folder)
    terminal = Console(width=TERMINAL_WIDTH, force_terminal=False, legacy_windows=False)
    monkeypatch.setattr(output, "console", terminal)


def _run(command: str) -> str:
    """Return what a command prints on each stream, and how it ends."""

    result = CliRunner().invoke(
        cli, command.split(), prog_name="ethernity run", terminal_width=HELP_WIDTH
    )
    printed = f"{result.stdout}--- errors\n{result.stderr}--- exit {result.exit_code}\n"
    return printed.replace("\\", "/")


@pytest.mark.parametrize("command", RECORDS)
def test_command_prints_what_was_recorded(command: str) -> None:
    assert _run(command) == RECORDS[command]


def test_every_command_has_a_recorded_help_preview_and_refusal() -> None:
    help_commands = ["--help", *(f"{name} --help" for name in COMMAND_NAMES)]
    prefix = [*help_commands, "unknown-command"]
    assert list(RECORDS)[: len(prefix)] == prefix
    examples = [cmd.split() for cmd in list(RECORDS)[len(prefix) :]]
    assert [args[0] for args in examples] == COMMAND_NAMES * 2
    for args, flag in zip(
        examples, ["--preview"] * len(COMMAND_NAMES) + ["--yes"] * len(COMMAND_NAMES), strict=True
    ):
        assert flag in args
