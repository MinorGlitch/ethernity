"""Background work must not describe itself with the user's recovery material."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.dom import DOMNode
from textual.worker import Worker

from ethernity.app.application import EthernityApp
from ethernity.tasks.restore import RestoreTaskState
from tests.support.app import run_app_test

RECOVERY_TEXT = "ybndr-fg8ej-kmcpq"


@pytest.mark.usefixtures("isolated_app_settings")
def test_source_assessment_worker_does_not_describe_the_pasted_text(monkeypatch) -> None:
    workers: list[Worker[object]] = []
    run_worker = DOMNode.run_worker

    def record_worker(self, *args, **kwargs):
        worker = run_worker(self, *args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(DOMNode, "run_worker", record_worker)

    async def check() -> None:
        state = RestoreTaskState(
            recovery_text=RECOVERY_TEXT, auth_text_file=Path("private-folder/auth.txt")
        )
        app = EthernityApp(restore_state=state)
        async with run_app_test(app):
            app.source_assessment_controller.request("restore")
            (worker,) = [worker for worker in workers if worker.name == "assess-restore-source"]
            await worker.wait()
        # Textual writes this text to its debug log whenever the worker changes state.
        logged = repr(worker)
        assert RECOVERY_TEXT not in logged
        assert "private-folder" not in logged

    asyncio.run(check())
