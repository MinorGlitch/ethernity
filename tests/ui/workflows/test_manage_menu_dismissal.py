"""The Manage menu closes as soon as attention moves to another control."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.command import CommandPalette
from textual.pilot import Pilot
from textual.widgets import Button, ListView, Select

from ethernity.app.application import EthernityApp
from ethernity.app.screens.file_picker import FilePickerScreen
from ethernity.app.widgets.workbench import WorkbenchSteps
from ethernity.app.workflow_registry import workflow_definition
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.task_types import TaskKey
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


async def _open_menu(app: EthernityApp, pilot: Pilot, task: TaskKey) -> None:
    await pilot.press(workflow_definition(task).shortcut)
    await wait_for_condition(pilot, lambda: app.active_task == task, f"{task} to open")
    assert await pilot.click("#nav-manage")
    menu = app.query_one("#nav-list", ListView)
    await wait_for_focus(pilot, menu)
    assert app.query_one("#nav-menu").display


def _assert_menu_closed(app: EthernityApp) -> None:
    menu = app.screen_stack[0].query_one("#nav-menu")
    assert not menu.display
    assert not app._nav_menu_open


@pytest.mark.parametrize(
    ("task", "selector"),
    [
        ("restore", "#restore-verification-options CollapsibleTitle"),
        ("backup", "#workbench-step-1"),
    ],
    ids=["collapsible-title", "step"],
)
def test_clicking_a_control_closes_the_menu(task: TaskKey, selector: str) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 60)) as pilot:
            await _open_menu(app, pilot, task)
            target = app.query_one(selector)
            x = target.region.right - 1
            assert not app.query_one("#nav-menu").region.contains(x, target.region.y)

            assert await pilot.click(target, offset=(target.region.width - 1, 0))
            await pilot.pause()

            _assert_menu_closed(app)
            assert app.screen.focused is not None
            assert app.screen.focused.id != "nav-manage"

    asyncio.run(run())


def test_clicking_a_dropdown_closes_the_menu_and_opens_its_options() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 60)) as pilot:
            await pilot.click(app.query_one(WorkbenchSteps).button_for("print"))
            await _open_menu(app, pilot, "backup")
            dropdown = app.query_one("#workspace-backup-paper-size", Select)

            assert await pilot.click(dropdown.query_one("SelectCurrent"))
            await pilot.pause()

            _assert_menu_closed(app)
            assert dropdown.expanded

    asyncio.run(run())


def test_loading_documents_closes_the_menu_behind_the_picker() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 60)) as pilot:
            await _open_menu(app, pilot, "restore")
            load = app.query_one("#workflow-restore-source-body-load", Button)

            assert await pilot.click(load, offset=(load.region.width - 2, 0))
            await wait_for_condition(
                pilot, lambda: isinstance(app.screen, FilePickerScreen), "the picker to open"
            )

            _assert_menu_closed(app)
            await pilot.press("escape")
            await wait_for_focus(pilot, load)
            _assert_menu_closed(app)

    asyncio.run(run())


@pytest.mark.parametrize("task", ["backup", "restore"])
def test_reviewing_with_missing_fields_closes_the_menu(task: TaskKey) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await _open_menu(app, pilot, task)

            await pilot.press("ctrl+r")

            await wait_for_focus(pilot, app.query_one(workflow_definition(task).initial_focus))
            _assert_menu_closed(app)

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_opening_the_preview_closes_the_menu(size: tuple[int, int], tmp_path: Path) -> None:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")

    async def run() -> None:
        app = EthernityApp(backup_state=BackupTaskState(input_paths=[source]))
        async with run_app_test(app, size=size) as pilot:
            await _open_menu(app, pilot, "backup")

            await pilot.press("f4")

            await wait_for_focus(pilot, app.query_one("#backup-design-preview"))
            _assert_menu_closed(app)

    asyncio.run(run())


def test_command_palette_closes_the_menu_and_returns_to_manage() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await _open_menu(app, pilot, "backup")

            await pilot.press("ctrl+p")

            assert CommandPalette.is_open(app)
            _assert_menu_closed(app)
            await pilot.press("escape")
            await wait_for_condition(
                pilot, lambda: not CommandPalette.is_open(app), "the palette to close"
            )
            await wait_for_focus(pilot, app.query_one("#nav-manage", Button))
            _assert_menu_closed(app)

    asyncio.run(run())


def test_manage_button_still_toggles_the_menu() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await _open_menu(app, pilot, "backup")
            assert await pilot.click("#nav-manage")
            await pilot.pause()
            _assert_menu_closed(app)
            assert await pilot.click("#nav-manage")
            await wait_for_focus(pilot, app.query_one("#nav-list", ListView))
            assert app.query_one("#nav-menu").display

    asyncio.run(run())
