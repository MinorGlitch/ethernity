"""Opening a task must finish even when its source inspection ends while the form mounts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Select

from ethernity.app.application import EthernityApp
from ethernity.app.source_assessment_controller import SourceAssessmentController
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.tasks.presentation.models import TaskPresentation
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import SourceAssessment
from ethernity.tasks.task_types import TaskKey
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


def _app_with_loaded_backup(source: Path) -> EthernityApp:
    app = EthernityApp(
        restore_state=RestoreTaskState(source_paths=[source], passphrase="test passphrase")
    )
    request = app.restore_state.source_assessment_request()
    assert request is not None
    app.restore_state.store_source_assessment(
        request,
        SourceAssessment(
            source_kind=request.source_kind,
            source_label=request.source_label,
            source_summary=request.source_summary,
            backup_identity="0123456789abcdef",
            version_summary="1 backup document found",
        ),
    )
    return app


@pytest.mark.parametrize("change_page_size", [True, False])
def test_add_files_opens_from_settings_when_the_loaded_backup_is_gone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change_page_size: bool
) -> None:
    source = tmp_path / "papers.pdf"
    source.write_bytes(b"backup")
    prepare_task = TaskCanvas.prepare_task
    inspected_during_mount: list[bool] = []
    mounted = asyncio.Event()
    assess = SourceAssessmentController._assess

    async def assess_after_mount(self: SourceAssessmentController, task: TaskKey, run: Any) -> None:
        if task == "add_files":
            await mounted.wait()
        await assess(self, task, run)

    monkeypatch.setattr(SourceAssessmentController, "_assess", assess_after_mount)

    async def prepare_until_inspected(canvas: TaskCanvas, presentation: TaskPresentation) -> None:
        app = canvas.app
        assert isinstance(app, EthernityApp)
        ui_state = app.workflow_ui_states.get(presentation.task_key)
        loading = ui_state is not None and ui_state.source_assessment_loading
        await prepare_task(canvas, presentation)
        if presentation.task_key == "add_files" and ui_state is not None:
            mounted.set()
            async with asyncio.timeout(5):
                while ui_state.source_assessment_loading:
                    await asyncio.sleep(0.01)
            inspected_during_mount.append(loading)

    monkeypatch.setattr(TaskCanvas, "prepare_task", prepare_until_inspected)

    async def run() -> None:
        app = _app_with_loaded_backup(source)
        async with run_app_test(app, size=(120, 40)) as pilot:
            await app.action_show_task("restore")
            await pilot.pause()
            assert app._loaded_backup_context is not None

            await app.action_show_task("settings")
            page_size = await wait_for_widget(pilot, "#setting-control-page_size")
            assert isinstance(page_size, Select)
            if change_page_size:
                paper = "LETTER" if app.settings_state.paper_size == "A4" else "A4"
                page_size.value = paper
                await wait_for_condition(
                    pilot, lambda: app.add_files_state.paper_size == paper, "the new page size"
                )
            source.unlink()
            page_size.focus()
            await wait_for_focus(pilot, page_size)

            await app.action_show_task("add_files")
            workspace = app.query_one("#add_files-workspace")
            await wait_for_condition(pilot, lambda: workspace.has_focus_within, "the form's focus")

            assert inspected_during_mount == [True]
            assert app.active_task == "add_files"
            ui_state = app.workflow_ui_states["add_files"]
            assert app.query_one(TaskCanvas).active_step in ui_state.step_keys

    asyncio.run(run())
