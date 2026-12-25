"""Finished diagnostics must not cover a review or a result that appeared meanwhile."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from ethernity.app.application import EthernityApp
from ethernity.app.screens.diagnostics import DiagnosticsScreen
from ethernity.app.widgets.review_task import TaskReview
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_result import TaskResult
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskDiagnostics, TaskExecutionResult
from ethernity.tasks.settings import SettingsTaskState
from tests.support.app import run_app_test
from tests.support.pilot import (
    click_when_ready,
    wait_for_condition,
    wait_for_review_preparation,
    wait_for_widget,
)

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


class _HeldBuild:
    """Keep the diagnostics build unfinished until the test releases it."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> TaskDiagnostics:
        self.started.set()
        assert self.release.wait(timeout=20)
        return TaskDiagnostics()


@pytest.fixture
def held_build(monkeypatch: pytest.MonkeyPatch) -> Iterator[_HeldBuild]:
    held = _HeldBuild()
    monkeypatch.setattr(BackupTaskState, "diagnostics", lambda _state: held())
    monkeypatch.setattr(
        BackupTaskState,
        "execute",
        lambda _state: TaskExecutionResult(status="succeeded", message="Backup complete."),
    )
    yield held
    held.release.set()


def _app(tmp_path: Path) -> EthernityApp:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    settings = SettingsTaskState.from_current()
    settings.set_setting_value("ui_show_internals", True)
    return EthernityApp(
        backup_state=BackupTaskState(input_paths=[source], output_dir=tmp_path / "documents"),
        settings_state=settings,
    )


@pytest.mark.parametrize("document_type", [TaskReview, TaskResult])
def test_diagnostics_do_not_open_over_a_document_that_appeared_later(
    held_build: _HeldBuild, tmp_path: Path, document_type: type[TaskReview] | type[TaskResult]
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            await click_when_ready(pilot, "#canvas-internals")
            await wait_for_condition(pilot, held_build.started.is_set, "the build to start")
            await pilot.press("ctrl+r")
            # Keys are dropped just after a review appears. The build must end after that.
            await wait_for_review_preparation(pilot)
            await wait_for_widget(pilot, "#review-execute")
            if document_type is TaskResult:
                await click_when_ready(pilot, "#review-execute")
                await wait_for_widget(pilot, "#result-close")
                await wait_for_condition(pilot, lambda: app.running_task is None, "the write")
            document = app.query_one(TaskCanvas).document
            assert isinstance(document, document_type)

            held_build.release.set()
            await wait_for_condition(pilot, lambda: not app._building_diagnostics, "the build")
            await pilot.pause(0.1)
            assert app.screen is app.screen_stack[0]
            assert app.query_one(TaskCanvas).document is document

    asyncio.run(run())


def test_diagnostics_requested_from_an_open_review_are_shown(
    held_build: _HeldBuild, tmp_path: Path
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            await pilot.press("ctrl+r")
            await wait_for_review_preparation(pilot)
            await wait_for_widget(pilot, "#review-execute")
            # The command palette offers diagnostics here too.
            await app.action_diagnostics()
            held_build.release.set()
            await wait_for_widget(pilot, "#diagnostics-title")
            assert isinstance(app.screen, DiagnosticsScreen)

    asyncio.run(run())
