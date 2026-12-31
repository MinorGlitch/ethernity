"""Scriptable commands can take the passphrase from a file or stdin instead of an option value."""

from __future__ import annotations

import pytest

from tests.support.commands import asked_of_the_task

SECRET = "correct horse battery staple"
COMMANDS = [
    ("backup", "backup"),
    ("restore", "restore"),
    ("add_files", "add-files"),
    ("rebuild", "rebuild"),
    ("replace_recovery_docs", "replace-recovery-docs"),
]


@pytest.mark.parametrize(
    ("module", "command", "line_ending"),
    [
        *(pytest.param(module, command, "\n", id=command) for module, command in COMMANDS),
        pytest.param("restore", "restore", "", id="restore without a line ending"),
        pytest.param("restore", "restore", "\r\n", id="restore with a Windows line ending"),
    ],
)
def test_passphrase_is_read_from_a_file(monkeypatch, tmp_path, module, command, line_ending):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_bytes(f"{SECRET}{line_ending}".encode())

    _, state = asked_of_the_task(
        monkeypatch, module, [command, "--passphrase-file", str(passphrase_file)]
    )

    assert state.passphrase == SECRET


def test_passphrase_is_read_from_stdin(monkeypatch):
    args = ["restore", "--passphrase-file", "-"]

    result, state = asked_of_the_task(monkeypatch, "restore", args, input=f"{SECRET}\n")
    assert result.output == ""

    assert state.passphrase == SECRET


@pytest.mark.parametrize(("module", "command"), COMMANDS)
def test_passphrase_option_still_works_and_omitting_both_gives_none(monkeypatch, module, command):
    _, state = asked_of_the_task(monkeypatch, module, [command, "--passphrase", SECRET])
    assert state.passphrase == SECRET

    _, state = asked_of_the_task(monkeypatch, module, [command])
    assert state.passphrase is None


def test_inner_and_trailing_spaces_are_part_of_the_passphrase(monkeypatch, tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text(" two  words \n", encoding="utf-8")

    _, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", str(passphrase_file)]
    )

    assert state.passphrase == " two  words "


def test_passphrase_option_and_file_together_are_a_usage_error(monkeypatch, tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text("from the file\n", encoding="utf-8")
    args = ["restore", "--passphrase", SECRET, "--passphrase-file", str(passphrase_file)]

    result, state = asked_of_the_task(monkeypatch, "restore", args, expect=2)

    assert state is None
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
def test_unusable_passphrase_file_is_a_command_error(monkeypatch, tmp_path, content, message):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_bytes(content)

    result, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", str(passphrase_file)], expect=1
    )

    assert state is None
    assert message in result.output
    assert "first" not in result.output
    assert "Traceback" not in result.output


def test_missing_passphrase_file_is_a_command_error(monkeypatch, tmp_path):
    missing = tmp_path / "absent.txt"

    result, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", str(missing)], expect=1
    )

    assert state is None
    assert "Cannot read the passphrase file" in result.output
    assert "Traceback" not in result.output


def test_empty_stdin_is_a_command_error(monkeypatch):
    result, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", "-"], input="", expect=1
    )

    assert state is None
    assert "No passphrase found in stdin." in result.output


def test_stdin_cannot_supply_the_passphrase_and_the_recovery_text(monkeypatch):
    args = ["restore", "--recovery-text", "-", "--passphrase-file", "-"]

    result, state = asked_of_the_task(monkeypatch, "restore", args, input=f"{SECRET}\n", expect=2)

    assert state is None
    assert "Stdin cannot supply both the passphrase and another input." in result.output
    assert SECRET not in result.output
