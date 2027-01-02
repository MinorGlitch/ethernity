"""Scriptable commands can take the passphrase from a file or stdin instead of an option value."""

from __future__ import annotations

import click
import pytest

from ethernity.run.passphrase import resolve_passphrase
from tests.support.commands import run_command

SECRET = "correct horse battery staple"


@pytest.mark.parametrize("line_ending", ["", "\n", "\r\n"])
def test_passphrase_file_preserves_spaces_and_removes_only_the_line_ending(tmp_path, line_ending):
    path = tmp_path / "passphrase.txt"
    path.write_bytes(f" two  words {line_ending}".encode())
    context = click.Context(click.Command("restore"))
    assert resolve_passphrase(context, None, path) == " two  words "


def test_stdin_unlock_is_acknowledged_without_echoing_the_passphrase():
    result = run_command(
        ["restore", "--scan", "pages", "--passphrase-file", "-", "--output", "here", "--preview"],
        input=SECRET + "\n",
    )
    assert "Passphrase" in result.output
    assert SECRET not in result.output


def test_passphrase_option_and_file_together_are_a_usage_error(tmp_path):
    passphrase_file = tmp_path / "passphrase.txt"
    passphrase_file.write_text("from the file\n", encoding="utf-8")
    args = ["restore", "--passphrase", SECRET, "--passphrase-file", str(passphrase_file)]

    result = run_command(args, expect=2)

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

    result = run_command(["restore", "--passphrase-file", passphrase_file], expect=1)

    assert message in result.output
    assert "first" not in result.output
    assert "Traceback" not in result.output


def test_empty_stdin_is_a_command_error():
    result = run_command(["restore", "--passphrase-file", "-"], input="", expect=1)

    assert "No passphrase found in stdin." in result.output


def test_stdin_cannot_supply_the_passphrase_and_the_recovery_text():
    args = ["restore", "--recovery-text", "-", "--passphrase-file", "-"]

    result = run_command(args, input=f"{SECRET}\n", expect=2)

    assert "Stdin cannot supply both the passphrase and another input." in result.output
    assert SECRET not in result.output
