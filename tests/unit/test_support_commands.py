"""The test helpers that run a command show what went wrong."""

from __future__ import annotations

import pytest

from ethernity.core.app_paths import XDG_CONFIG_ENV
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from tests.support.commands import asked_of_the_task, run_command

BACKUP = ["backup", "--input", "secret.txt"]


def test_a_wrong_exit_code_shows_the_command_and_its_output() -> None:
    with pytest.raises(AssertionError) as failure:
        run_command(["restore", "--output", "two words", "--yes"])

    message = str(failure.value)
    assert "ethernity run restore --output 'two words' --yes" in message
    assert "ended with exit code 1, not 0" in message
    assert "exception: SystemExit(1)" in message
    assert "Error: Restore is not ready." in message
    assert failure.value.__cause__ is None


def test_a_command_that_was_expected_to_fail_and_did_not_is_a_failure() -> None:
    with pytest.raises(AssertionError, match="ended with exit code 0, not 1"):
        run_command([*BACKUP, "--preview"], expect=1)


def test_a_defect_in_the_command_is_the_cause_of_the_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    defect = TypeError("Invalid internal argument.")

    def fail(_request: BackupRequest) -> None:
        raise defect

    monkeypatch.setattr(service, "create_backup", fail)
    with pytest.raises(AssertionError, match="Invalid internal argument") as failure:
        run_command([*BACKUP, "--yes"])
    assert failure.value.__cause__ is defect


def test_a_command_gives_back_what_it_printed_on_each_stream() -> None:
    result = run_command(["backup", "--preview"], expect=1)

    assert "Documents to create" in result.stdout
    assert result.stderr == "Error: Backup is not ready.\n"


def test_the_environment_is_changed_for_the_command_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    folder = tmp_path / "ethernity"
    folder.mkdir()
    (folder / "config.toml").write_text("[page\nsize = ", encoding="utf-8")

    broken = run_command(BACKUP, env={XDG_CONFIG_ENV: str(tmp_path)}, expect=1)
    _, state = asked_of_the_task(monkeypatch, "backup", BACKUP)

    assert str(folder) in broken.output.replace("\n", "")
    assert state.paper_size == "A4"


def test_the_task_gets_what_the_command_was_told_and_does_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", "-"], input="two words\n"
    )

    assert result.output == ""
    assert state.passphrase == "two words"


def test_a_command_that_is_refused_does_not_reach_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    result, state = asked_of_the_task(
        monkeypatch, "restore", ["restore", "--passphrase-file", "-"], input="", expect=1
    )

    assert "No passphrase found in stdin." in result.output
    assert state is None
