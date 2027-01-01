"""Scriptable commands can take the passphrase from a file or stdin instead of an option value."""

from __future__ import annotations

import pytest

from tests.support.commands import capture_request

SECRET = "correct horse battery staple"


# Backup resolves its own options. Restore, add-files, rebuild and replacement use
# recovery_options, and each also receives a passphrase in the real CLI transcripts.
@pytest.mark.parametrize(
    ("command", "line_ending"),
    [("backup", "\n"), ("restore", "\n"), ("restore", ""), ("restore", "\r\n")],
)
def test_passphrase_is_read_from_a_file(tmp_path, command, line_ending):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_bytes(f"{SECRET}{line_ending}".encode())

    _, state = capture_request(command, "--passphrase-file", passphrase_file)

    assert (state if command == "backup" else state.inputs).passphrase == SECRET


def test_passphrase_is_read_from_stdin():
    args = ["restore", "--passphrase-file", "-"]

    result, state = capture_request(*args, input=f"{SECRET}\n")
    assert result.output == ""

    assert state.inputs.passphrase == SECRET


@pytest.mark.parametrize("command", ["backup", "restore"])
def test_passphrase_option_still_works_and_omitting_both_gives_none(command):
    _, state = capture_request(command, "--passphrase", SECRET)
    assert (state if command == "backup" else state.inputs).passphrase == SECRET

    _, state = capture_request(command)
    assert (state if command == "backup" else state.inputs).passphrase is None


def test_inner_and_trailing_spaces_are_part_of_the_passphrase(tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text(" two  words \n", encoding="utf-8")

    _, state = capture_request("restore", "--passphrase-file", passphrase_file)

    assert state.inputs.passphrase == " two  words "


def test_passphrase_option_and_file_together_are_a_usage_error(tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text("from the file\n", encoding="utf-8")
    args = ["restore", "--passphrase", SECRET, "--passphrase-file", str(passphrase_file)]

    result, state = capture_request(*args, expect=2)

    assert state is None
    assert "Use either --passphrase or --passphrase-file, not both." in result.output
    assert SECRET not in result.output


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"\n", "No passphrase found in the passphrase file."),
        (b"first\nsecond\n", "Expected a single-line passphrase in the passphrase file."),
        (b"\xff\xfe\n", "Cannot read the passphrase file"),
        (None, "Cannot read the passphrase file"),
    ],
)
def test_unusable_passphrase_file_is_a_command_error(tmp_path, content, message):
    passphrase_file = tmp_path / "passphrase.txt"
    if content is not None:
        passphrase_file.write_bytes(content)

    result, state = capture_request("restore", "--passphrase-file", passphrase_file, expect=1)

    assert state is None
    assert message in result.output
    assert "first" not in result.output
    assert "Traceback" not in result.output


def test_empty_stdin_is_a_command_error():
    result, state = capture_request("restore", "--passphrase-file", "-", input="", expect=1)

    assert state is None
    assert "No passphrase found in stdin." in result.output


def test_stdin_cannot_supply_the_passphrase_and_the_recovery_text():
    args = ["restore", "--recovery-text", "-", "--passphrase-file", "-"]

    result, state = capture_request(*args, input=f"{SECRET}\n", expect=2)

    assert state is None
    assert "Stdin cannot supply both the passphrase and another input." in result.output
    assert SECRET not in result.output
