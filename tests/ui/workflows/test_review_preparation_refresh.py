"""A review that could not be prepared redraws the form once."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest
from textual.widgets import Button

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.task_types import TaskKey, TaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus, wait_for_review_preparation

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


@pytest.mark.parametrize("task", ["backup", "restore"])
def test_failed_preparation_redraws_the_form_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, task: TaskKey
) -> None:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")

    redraws: list[bool] = []
    locked_form_drawn = threading.Event()

    def fail(_state: TaskState, *, force: bool = False) -> None:
        assert locked_form_drawn.wait(timeout=10)
        raise RuntimeError("The test stopped the preparation.")

    for state in (BackupTaskState, RestoreTaskState):
        monkeypatch.setattr(state, "prepare_review", fail, raising=False)

    async def run() -> None:
        app = EthernityApp(
            backup_state=BackupTaskState(input_paths=[source], output_dir=tmp_path / "documents"),
            restore_state=RestoreTaskState(
                source_paths=[source], passphrase="test passphrase", output_path=tmp_path / "out"
            ),
        )
        async with run_app_test(app, size=(120, 36), notifications=True) as pilot:
            await app._show_task(task)
            await wait_for_condition(
                pilot,
                lambda: all(worker.group != "source-view" for worker in app.workers),
                "the form to settle",
            )
            primary = app.query_one("#canvas-primary", Button)
            primary.focus()
            await wait_for_focus(pilot, primary)

            apply_view = app._apply_task_view

            def record(view) -> None:
                preparing = app._preparing_review_task is not None
                redraws.append(preparing)
                apply_view(view)
                if preparing:
                    locked_form_drawn.set()

            monkeypatch.setattr(app, "_apply_task_view", record)
            await pilot.press("ctrl+r")
            await wait_for_review_preparation(pilot)
            await wait_for_focus(pilot, primary)
            await pilot.pause(0.1)

            assert redraws == [True, False]
            assert not app.query_one("#task-workspaces").disabled
            assert not app.query_one("#task-action-bar").disabled
            assert str(primary.label) == f"Review {task}"
            assert app.query_one(TaskCanvas).document is None
            assert any("could not prepare the review" in n.message for n in app._notifications)

    asyncio.run(run())
