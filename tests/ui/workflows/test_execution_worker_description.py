"""The worker that writes a task must not describe itself with the task's input."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.dom import DOMNode
from textual.worker import Worker

from ethernity.app.application import EthernityApp
from ethernity.app.execution import ReviewedTask
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_widget

PASSPHRASE = "test-only phrase"


@pytest.mark.usefixtures("isolated_app_settings")
def test_execution_worker_has_a_plain_description(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "private-record.txt"
    source.write_text("Family records\n")
    workers: list[Worker[object]] = []
    run_worker = DOMNode.run_worker

    def record_worker(self, *args, **kwargs):
        worker = run_worker(self, *args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(DOMNode, "run_worker", record_worker)
    monkeypatch.setattr(
        BackupTaskState,
        "execute",
        lambda _state: TaskExecutionResult(status="succeeded", message="Backup complete."),
    )

    async def run() -> None:
        state = BackupTaskState(
            input_paths=[source], passphrase=PASSPHRASE, output_dir=tmp_path / "documents"
        )
        app = EthernityApp(backup_state=state)
        async with run_app_test(app, size=(120, 36)) as pilot:
            app.execution_controller.start(ReviewedTask.capture("backup", app.backup_state))
            await wait_for_widget(pilot, "#result-close")
        (worker,) = [worker for worker in workers if worker.group == "task-execution"]
        assert worker.description == "Run the backup task"
        # Textual writes this text to its debug log whenever the worker changes state.
        logged = repr(worker)
        assert PASSPHRASE not in logged
        assert "private-record" not in logged
        assert "ReviewedTask" not in logged

    asyncio.run(run())
