"""An emptied maintenance task must stop looking started, even after a saved default changed."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Select

from ethernity.app.application import EthernityApp
from ethernity.app.backup_context import MAINTENANCE_TASKS
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


async def _change_page_size(app: EthernityApp, pilot: AppPilot) -> None:
    page_size = "LETTER" if app.settings_state.paper_size == "A4" else "A4"
    await app.action_show_task("settings")
    await wait_for_widget(pilot, "#setting-control-page_size")
    app.query_one("#setting-control-page_size", Select).value = page_size
    await wait_for_condition(
        pilot, lambda: app.kit_state.paper_size == page_size, "page size to reach the tasks"
    )


@pytest.mark.parametrize("emptied_by", ["clear action", "removing the file"])
def test_emptied_task_is_not_marked_after_a_saved_default_changed(emptied_by: str) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            app.add_files_state.input_paths.append(Path("user-selected-file.txt"))
            app.rebuild_state.source_paths.append(Path("user-selected-backup.pdf"))
            await _change_page_size(app, pilot)
            started = {
                "add_files": "in-progress",
                "rebuild": "in-progress",
                "replace_recovery_docs": "",
            }
            assert app._navigation_task_states(MAINTENANCE_TASKS) == started

            if emptied_by == "clear action":
                await app.action_show_task("add_files")
                app.action_clear_task()
                await pilot.pause()
            else:
                app.add_files_state.input_paths.clear()

            assert app.add_files_state.input_paths == []
            assert app._navigation_task_states(MAINTENANCE_TASKS) == started | {"add_files": ""}

    asyncio.run(run())


@pytest.mark.parametrize(("chosen", "changes"), [("A4", 1), ("LETTER", 2)])
def test_chosen_page_size_is_marked_once_it_differs_from_the_saved_one(
    chosen: str, changes: int
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            assert app.settings_state.paper_size == "A4"
            app.rebuild_state.paper_size = chosen
            for _ in range(changes):
                await _change_page_size(app, pilot)

            assert app.rebuild_state.paper_size == chosen != app.settings_state.paper_size
            assert app._navigation_task_states(("rebuild",)) == {"rebuild": "in-progress"}

    asyncio.run(run())
