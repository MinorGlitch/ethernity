"""Quitting asks first only when it would discard something the user entered."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Static

from ethernity.app.application import EthernityApp
from ethernity.app.screens.confirm_action import ConfirmActionScreen
from ethernity.app.widgets.passphrase_input import PassphraseInput
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_result import TaskResult
from ethernity.app.workflow_registry import WORKFLOWS
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import (
    click_when_ready,
    wait_for_condition,
    wait_for_focus,
    wait_for_review_preparation,
    wait_for_widget,
)

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Record a request to exit without ending the test session."""
    calls: list[None] = []
    monkeypatch.setattr(EthernityApp, "exit", lambda *_args, **_kwargs: calls.append(None))
    return calls


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    return source


async def _add_file(app: EthernityApp, pilot: AppPilot, source: Path) -> None:
    app.backup_state.input_paths.append(source)
    app.refresh_task_view()
    await pilot.pause()


async def _confirmation(app: EthernityApp, pilot: AppPilot) -> ConfirmActionScreen:
    await wait_for_condition(
        pilot, lambda: isinstance(app.screen, ConfirmActionScreen), "the question"
    )
    screen = app.screen
    assert isinstance(screen, ConfirmActionScreen)
    return screen


def test_quit_key_exits_at_once_after_only_looking_around(exits: list[None]) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            for workflow in WORKFLOWS:
                await app.action_show_task(workflow.key)
                await pilot.pause()
            await app.action_show_task("backup")
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
            assert app.screen is app.screen_stack[0]
            assert exits == [None]

    asyncio.run(run())


@pytest.mark.parametrize("confirm", [True, False])
def test_quit_key_asks_after_a_file_was_added(
    exits: list[None], tmp_path: Path, confirm: bool
) -> None:
    source = _source(tmp_path)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await _add_file(app, pilot, source)
            primary = app.query_one("#canvas-primary")
            primary.focus()
            await wait_for_focus(pilot, primary)
            await pilot.press("q")
            question = await _confirmation(app, pilot)
            assert exits == []
            title = question.query_one("#confirm-action-title", Static)
            assert str(title.content) == "Quit Ethernity?"
            # Enter keeps the input.
            await wait_for_focus(pilot, question.query_one("#confirm-action-cancel"))

            await click_when_ready(
                pilot, "#confirm-action-confirm" if confirm else "#confirm-action-cancel"
            )
            await wait_for_condition(
                pilot, lambda: app.screen is app.screen_stack[0], "the question to close"
            )
            assert exits == ([None] if confirm else [])
            assert app.backup_state.input_paths == [source]
            await wait_for_focus(pilot, primary)

    asyncio.run(run())


def test_quit_key_asks_about_a_task_that_is_not_on_screen(
    exits: list[None], tmp_path: Path
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await _add_file(app, pilot, _source(tmp_path))
            await app.action_show_task("kit")
            await pilot.pause()
            await pilot.press("q")
            await _confirmation(app, pilot)
            await pilot.press("escape")
            await wait_for_condition(
                pilot, lambda: app.screen is app.screen_stack[0], "the question to close"
            )
            assert exits == []
            assert app.active_task == "kit"

    asyncio.run(run())


def test_quit_key_asks_about_values_that_were_rejected(exits: list[None]) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            app.workflow_ui_states["replace_recovery_docs"].set_invalid_draft(
                "recovery", {"threshold": "9"}, message="Choose a smaller number."
            )
            await pilot.press("q")
            await _confirmation(app, pilot)
            assert exits == []

    asyncio.run(run())


def test_quit_key_asks_about_settings_that_were_not_saved(exits: list[None]) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            app.settings_state.save_pending = True
            await pilot.press("q")
            await _confirmation(app, pilot)
            assert exits == []

    asyncio.run(run())


def test_quit_command_asks_about_a_passphrase_still_in_its_field(exits: list[None]) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await app.action_show_task("restore")
            await pilot.pause()
            field = app.query_one("#restore-workspace").query(PassphraseInput).first()
            field.value = "test-only phrase"
            await app.action_quit()
            await _confirmation(app, pilot)
            assert exits == []
            assert app.restore_state.passphrase == "test-only phrase"

    asyncio.run(run())


def test_quit_key_does_not_ask_after_a_finished_backup(
    exits: list[None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        BackupTaskState,
        "execute",
        lambda _state: TaskExecutionResult(status="succeeded", message="Backup complete."),
    )

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            app.backup_state.output_dir = tmp_path / "documents"
            await _add_file(app, pilot, _source(tmp_path))
            await pilot.press("ctrl+r")
            await wait_for_review_preparation(pilot)
            await click_when_ready(pilot, "#review-execute")
            await wait_for_widget(pilot, "#result-close")
            assert isinstance(app.query_one(TaskCanvas).document, TaskResult)

            # Closing this result clears the backup form, so quitting loses nothing.
            await pilot.press("q")
            await pilot.pause()
            assert app.screen is app.screen_stack[0]
            assert exits == [None]

            app.kit_state.output_path = tmp_path / "chosen-kit.pdf"
            await pilot.press("q")
            await _confirmation(app, pilot)
            assert exits == [None]

    asyncio.run(run())


def test_ctrl_q_still_exits_at_once_and_ctrl_c_still_names_it(
    exits: list[None], tmp_path: Path
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await _add_file(app, pilot, _source(tmp_path))
            app.query_one("#canvas-primary").focus()
            await pilot.press("ctrl+c")
            await pilot.pause()
            (notice,) = app._notifications
            assert notice.title == "Do you want to quit?"
            assert notice.message == "Press [b]ctrl+q[/b] to quit the app"

            await pilot.press("ctrl+q")
            await pilot.pause()
            assert app.screen is app.screen_stack[0]
            assert exits == [None]

    asyncio.run(run())
