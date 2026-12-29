"""Which errors the backup diagnostics tell, and which are mistakes in the program."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.tasks import backup
from ethernity.tasks.backup import BackupTaskState


@pytest.fixture
def state(tmp_path: Path) -> BackupTaskState:
    (tmp_path / "will.txt").write_text("the house goes to Ada", encoding="utf-8")
    return BackupTaskState(input_paths=[tmp_path / "will.txt"])


@pytest.mark.parametrize("error", [OSError, RuntimeError, ValueError])
def test_what_is_wrong_outside_the_program_is_told(
    state: BackupTaskState, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def fail(_request: object) -> None:
        raise error("no such thing")

    monkeypatch.setattr(backup, "prepare_backup_run", fail)
    (block,) = state.diagnostics().blocks
    assert block.content == f"{error.__name__}: no such thing"


def test_a_mistake_in_the_program_is_not_hidden(
    state: BackupTaskState, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_request: object) -> None:
        raise TypeError("a mistake")

    monkeypatch.setattr(backup, "prepare_backup_run", fail)
    with pytest.raises(TypeError, match="a mistake"):
        state.diagnostics()
