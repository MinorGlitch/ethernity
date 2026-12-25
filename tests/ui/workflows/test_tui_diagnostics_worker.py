"""Backup diagnostics are built without blocking the interface."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.widgets import Button, Static

from ethernity.app.application import EthernityApp
from ethernity.app.screens.diagnostics import DiagnosticsScreen
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskDiagnostics
from ethernity.tasks.settings import SettingsTaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


class _HeldBuild:
    """Run the real build, but keep it unfinished until the test releases it."""

    def __init__(self, build: Callable[[BackupTaskState], TaskDiagnostics]) -> None:
        self.build = build
        self.threads: list[int] = []
        self.results: list[TaskDiagnostics] = []
        self.release = threading.Event()

    def __call__(self, state: BackupTaskState) -> TaskDiagnostics:
        self.threads.append(threading.get_ident())
        # The timeout lets a build on the event loop fail its assertion instead of hanging.
        self.release.wait(timeout=5)
        result = self.build(state)
        self.results.append(result)
        return result


@pytest.fixture
def held_build(monkeypatch: pytest.MonkeyPatch) -> _HeldBuild:
    held = _HeldBuild(BackupTaskState.diagnostics)
    monkeypatch.setattr(BackupTaskState, "diagnostics", lambda state: held(state))
    return held


def _app(tmp_path: Path) -> EthernityApp:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    settings = SettingsTaskState.from_current()
    settings.set_setting_value("ui_show_internals", True)
    return EthernityApp(
        backup_state=BackupTaskState(input_paths=[source], output_dir=tmp_path / "documents"),
        settings_state=settings,
    )


def test_diagnostics_build_leaves_the_event_loop_free(
    held_build: _HeldBuild, tmp_path: Path
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 32), notifications=True) as pilot:
            await pilot.click("#canvas-internals")
            await wait_for_condition(pilot, lambda: bool(held_build.threads), "the build to start")
            assert threading.get_ident() not in held_build.threads

            # The form still reacts, and a second request does not repeat the work.
            app.query_one("#canvas-primary", Button).focus()
            await wait_for_focus(pilot, app.query_one("#canvas-primary"))
            await pilot.click("#canvas-internals")
            assert len(held_build.threads) == 1
            assert any("preparing diagnostics" in n.message for n in app._notifications)
            # Later edits do not reach the build that is already running.
            app.backup_state.input_paths.clear()

            held_build.release.set()
            await wait_for_widget(pilot, "#diagnostics-title")
            assert isinstance(app.screen, DiagnosticsScreen)
            assert app.screen._diagnostics is held_build.results[0]
            title = app.screen.query_one("#diagnostics-title", Static)
            assert str(title.content) == "Backup diagnostics"
            entries = next(
                block for block in held_build.results[0].blocks if block.title == "Input entries"
            )
            assert "record.txt" in entries.content

            await pilot.press("escape")
            app.backup_state.input_paths.append(tmp_path / "record.txt")
            app.refresh_task_view()
            await pilot.pause()
            await pilot.click("#canvas-internals")
            await wait_for_widget(pilot, "#diagnostics-title")
            assert len(held_build.threads) == 2

    asyncio.run(run())


def test_diagnostics_do_not_open_over_another_task(held_build: _HeldBuild, tmp_path: Path) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 32)) as pilot:
            await pilot.click("#canvas-internals")
            await wait_for_condition(pilot, lambda: bool(held_build.threads), "the build to start")
            await app._show_task("restore")
            held_build.release.set()
            await wait_for_condition(pilot, lambda: bool(held_build.results), "the build to end")
            await pilot.pause(0.1)
            assert app.active_task == "restore"
            assert app.screen is app.screen_stack[0]

    asyncio.run(run())
