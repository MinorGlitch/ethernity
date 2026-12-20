"""The saved quiet and color preferences, and their flags, change scriptable command output."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.run import output
from ethernity.run.cli import cli
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.settings import SettingsTaskState

BACKUP = ["backup", "--input", "secret.txt"]
REVIEW_TABLE_HEADING = "Documents to create"
QUORUM_WARNING = "Keep at least 2 of the 5"


@pytest.fixture(autouse=True)
def _isolated_output(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(output, "_NO_COLOR_FROM_ENVIRONMENT", False)
    monkeypatch.setattr(
        BackupTaskState,
        "execute",
        lambda _state: TaskExecutionResult(status="succeeded", message="Backup documents created."),
    )


def _config_with(tmp_path: Path, **settings_values: object) -> list[str]:
    config_path = tmp_path / "config.toml"
    config_path.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    settings = SettingsTaskState.from_current(config_path)
    for key, value in settings_values.items():
        settings.set_setting_value(key, value)
    assert settings.execute().ok
    return ["--config", str(config_path)]


def test_review_tables_are_printed_by_default() -> None:
    result = CliRunner().invoke(cli, [*BACKUP, "--yes"])

    assert result.exit_code == 0
    assert REVIEW_TABLE_HEADING in result.output
    assert "Backup documents created." in result.output


@pytest.mark.parametrize("source", ["flag", "saved"])
def test_quiet_keeps_the_result_and_warnings_but_drops_review_tables(tmp_path, source) -> None:
    options = ["--quiet"] if source == "flag" else _config_with(tmp_path, ui_quiet=True)

    result = CliRunner().invoke(cli, [*options, *BACKUP, "--recovery-count", "5", "--yes"])

    assert result.exit_code == 0
    assert REVIEW_TABLE_HEADING not in result.output
    assert QUORUM_WARNING in " ".join(result.output.split())
    assert "Backup documents created." in result.output


def test_quiet_still_shows_a_preview_that_was_asked_for() -> None:
    result = CliRunner().invoke(cli, ["--quiet", *BACKUP, "--preview"])

    assert result.exit_code == 0
    assert REVIEW_TABLE_HEADING in result.output


def test_quiet_still_explains_why_a_task_cannot_run() -> None:
    result = CliRunner().invoke(cli, ["--quiet", "backup", "--yes"])

    assert result.exit_code == 1
    assert REVIEW_TABLE_HEADING in result.output
    assert "Error: Backup is not ready." in result.output


@pytest.mark.parametrize("source", ["flag", "saved"])
def test_no_color_turns_color_off_for_that_command_only(tmp_path, source) -> None:
    options = ["--no-color"] if source == "flag" else _config_with(tmp_path, ui_no_color=True)

    assert CliRunner().invoke(cli, [*options, *BACKUP, "--preview"]).exit_code == 0
    assert output.console.no_color is True

    assert CliRunner().invoke(cli, [*BACKUP, "--preview"]).exit_code == 0
    assert output.console.no_color is False


def test_unusable_config_does_not_break_help_or_output_setup(tmp_path) -> None:
    config_path = tmp_path / "broken.toml"
    config_path.write_text("[ui\nquiet = ", encoding="utf-8")

    result = CliRunner().invoke(cli, ["--config", str(config_path), "backup", "--help"])

    assert result.exit_code == 0
    assert "--passphrase-file" in result.output
    assert output.console.no_color is False
