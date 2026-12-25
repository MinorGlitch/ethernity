"""Changing a saved default must not make an untouched maintenance task look started."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Select

from ethernity.app.application import EthernityApp
from ethernity.app.backup_context import MAINTENANCE_TASKS
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import SourceAssessment
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


async def _change_page_size(app: EthernityApp, pilot: AppPilot) -> None:
    page_size = "LETTER" if app.settings_state.paper_size == "A4" else "A4"
    await app.action_show_task("settings")
    await wait_for_widget(pilot, "#setting-control-page_size")
    app.query_one("#setting-control-page_size", Select).value = page_size
    await wait_for_condition(
        pilot, lambda: app.rebuild_state.paper_size == page_size, "page size to reach the tasks"
    )


def test_changed_page_size_marks_only_tasks_the_user_started() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            app.add_files_state.input_paths.append(Path("user-selected-file.txt"))
            before = app._navigation_task_states(MAINTENANCE_TASKS)
            assert before == {
                "add_files": "in-progress",
                "rebuild": "",
                "replace_recovery_docs": "",
            }

            await _change_page_size(app, pilot)
            assert app._navigation_task_states(MAINTENANCE_TASKS) == before
            await _change_page_size(app, pilot)
            assert app._navigation_task_states(MAINTENANCE_TASKS) == before

    asyncio.run(run())


def test_loaded_backup_is_reused_after_page_size_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "rearranged-papers.pdf"
    source.write_bytes(b"backup")

    async def run() -> None:
        restore = RestoreTaskState(source_paths=[source], passphrase="test passphrase")
        app = EthernityApp(restore_state=restore)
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
        async with run_app_test(app, size=(120, 40)) as pilot:
            await app.action_show_task("restore")
            await pilot.pause()
            assert app._loaded_backup_context is not None

            await _change_page_size(app, pilot)
            # The saved file changed, so the reused source is inspected again. Only record that.
            inspected: list[str] = []
            monkeypatch.setattr(app.source_assessment_controller, "request", inspected.append)
            await app.action_show_task("add_files")
            await pilot.pause()

            assert inspected == ["add_files"]
            assert app.add_files_state.source_paths == [source]
            assert app.add_files_state.passphrase == "test passphrase"

    asyncio.run(run())
