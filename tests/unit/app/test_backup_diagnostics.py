"""Which errors the backup diagnostics tell, and which are mistakes in the program."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk import diagnostics
from ethernity.jobs.backup.request import BackupRequest


@pytest.fixture
def state(tmp_path: Path) -> BackupRequest:
    (tmp_path / "will.txt").write_text("the house goes to Ada", encoding="utf-8")
    return BackupRequest(input_paths=[tmp_path / "will.txt"])


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (OSError, "Preparing it failed. The error: OSError"),
        (RuntimeError, "Preparing it failed. The error: RuntimeError"),
        (ValueError, "Preparing it failed. The error: ValueError"),
        (PermissionError, "A file you marked can't be read."),
    ],
)
def test_what_is_wrong_outside_the_program_is_told(
    state: BackupRequest, monkeypatch: pytest.MonkeyPatch, error: type[Exception], reason: str
) -> None:
    def fail(_request: object) -> None:
        raise error("no such thing")

    monkeypatch.setattr(diagnostics, "prepare_backup_run", fail)
    (block,) = diagnostics._look_inside(state)
    assert block.content == reason


def test_a_mistake_in_the_program_is_not_hidden(
    state: BackupRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_request: object) -> None:
        raise TypeError("a mistake")

    monkeypatch.setattr(diagnostics, "prepare_backup_run", fail)
    with pytest.raises(TypeError, match="a mistake"):
        diagnostics._look_inside(state)
