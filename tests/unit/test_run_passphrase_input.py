"""Scriptable commands can take the passphrase from a file or stdin instead of an option value."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from ethernity.run.cli import cli

SECRET = "correct horse battery staple"
COMMANDS = [
    ("backup", "backup"),
    ("restore", "restore"),
    ("add_files", "add-files"),
    ("rebuild", "rebuild"),
    ("replace_recovery_docs", "replace-recovery-docs"),
]


@pytest.fixture(autouse=True)
def _without_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def run_command(monkeypatch: pytest.MonkeyPatch):
    """Invoke a command and return the result with the task state it would have run."""

    def invoke(module: str, args: list[str], stdin: str | None = None):
        states = []
        monkeypatch.setattr(
            f"ethernity.run.commands.{module}.run_task",
            lambda state, **_options: states.append(state),
        )
        result = CliRunner().invoke(cli, args, input=stdin)
        return result, (states[0] if states else None)

    return invoke


@pytest.mark.parametrize(
    ("module", "command", "line_ending"),
    [
        *(pytest.param(module, command, "\n", id=command) for module, command in COMMANDS),
        pytest.param("restore", "restore", "", id="restore without a line ending"),
        pytest.param("restore", "restore", "\r\n", id="restore with a Windows line ending"),
    ],
)
def test_passphrase_is_read_from_a_file(run_command, tmp_path, module, command, line_ending):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_bytes(f"{SECRET}{line_ending}".encode())

    result, state = run_command(module, [command, "--passphrase-file", str(passphrase_file)])

    assert result.exit_code == 0, result.output
    assert state.passphrase == SECRET


def test_passphrase_is_read_from_stdin(run_command):
    args = ["restore", "--passphrase-file", "-"]

    result, state = run_command("restore", args, stdin=f"{SECRET}\n")

    assert result.exit_code == 0, result.output
    assert state.passphrase == SECRET


@pytest.mark.parametrize(("module", "command"), COMMANDS)
def test_passphrase_option_still_works_and_omitting_both_gives_none(run_command, module, command):
    result, state = run_command(module, [command, "--passphrase", SECRET])
    assert result.exit_code == 0, result.output
    assert state.passphrase == SECRET

    result, state = run_command(module, [command])
    assert result.exit_code == 0, result.output
    assert state.passphrase is None


def test_inner_and_trailing_spaces_are_part_of_the_passphrase(run_command, tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text(" two  words \n", encoding="utf-8")

    _result, state = run_command("restore", ["restore", "--passphrase-file", str(passphrase_file)])

    assert state.passphrase == " two  words "


def test_passphrase_option_and_file_together_are_a_usage_error(run_command, tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text("from the file\n", encoding="utf-8")
    args = ["restore", "--passphrase", SECRET, "--passphrase-file", str(passphrase_file)]

    result, state = run_command("restore", args)

    assert state is None
    assert result.exit_code == 2
    assert "Use either --passphrase or --passphrase-file, not both." in result.output
    assert SECRET not in result.output


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\n", "No passphrase found in the passphrase file."),
        (b"first\nsecond\n", "Expected a single-line passphrase in the passphrase file."),
        (b"\xff\xfe\n", "Cannot read the passphrase file"),
    ],
)
def test_unusable_passphrase_file_is_a_command_error(run_command, tmp_path, content, message):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_bytes(content)

    result, state = run_command("restore", ["restore", "--passphrase-file", str(passphrase_file)])

    assert state is None
    assert result.exit_code == 1
    assert message in result.output
    assert "first" not in result.output
    assert "Traceback" not in result.output


def test_missing_passphrase_file_is_a_command_error(run_command, tmp_path):
    missing = tmp_path / "absent.txt"

    result, state = run_command("restore", ["restore", "--passphrase-file", str(missing)])

    assert state is None
    assert result.exit_code == 1
    assert "Cannot read the passphrase file" in result.output
    assert "Traceback" not in result.output


def test_empty_stdin_is_a_command_error(run_command):
    result, state = run_command("restore", ["restore", "--passphrase-file", "-"], stdin="")

    assert state is None
    assert result.exit_code == 1
    assert "No passphrase found in stdin." in result.output


def test_stdin_cannot_supply_the_passphrase_and_the_recovery_text(run_command):
    args = ["restore", "--recovery-text", "-", "--passphrase-file", "-"]

    result, state = run_command("restore", args, stdin=f"{SECRET}\n")

    assert state is None
    assert result.exit_code == 2
    assert "Stdin cannot supply both the passphrase and another input." in result.output
    assert SECRET not in result.output
