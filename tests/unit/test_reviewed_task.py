"""What was reviewed is what runs, whatever changes afterwards."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.reviewed import ReviewedTask


def _state(config_path: Path) -> BackupTaskState:
    return BackupTaskState(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("reviewed-output"),
        config_path=config_path,
    )


def _output_dir(state: object) -> Path | None:
    assert isinstance(state, BackupTaskState)
    return state.output_dir


def test_a_reviewed_task_keeps_what_was_reviewed(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    state = _state(config_path)

    reviewed = ReviewedTask.capture("backup", state)
    state.output_dir = Path("edited-output")
    config_path.write_text("changed", encoding="utf-8")
    attempt = reviewed.execution_state()
    assert isinstance(attempt, BackupTaskState)
    attempt.output_dir = Path("attempt-only-output")

    assert _output_dir(reviewed.state_snapshot) == Path("reviewed-output")
    assert _output_dir(reviewed.execution_state()) == Path("reviewed-output")
    assert reviewed.plan.output_paths == (Path("reviewed-output/backup-<id>"),)
    details = {detail.label: detail.value for detail in reviewed.review_details}
    assert details["Files"] == "1 file"
    assert details["Destination"] == str(Path("reviewed-output/backup-<id>").absolute())
    assert reviewed.reviewed_config.contents == DEFAULT_CONFIG_PATH.read_bytes()


def test_a_settings_file_that_is_not_there_can_not_be_reviewed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="config file not found"):
        ReviewedTask.capture("backup", _state(tmp_path / "missing.toml"))
