"""An open button reports what the system viewer did, not just that it was asked."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from textual.widgets import Button

from ethernity.app import output_paths
from ethernity.app.application import EthernityApp
from ethernity.app.widgets import design_preview
from ethernity.app.widgets.settings_form import SettingsForm
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_result import TaskResult
from ethernity.tasks.models import TaskExecutionResult
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition

pytestmark = [
    pytest.mark.usefixtures("isolated_app_settings"),
    pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX launcher script"),
]


def _install_launcher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str) -> None:
    """Put a fake system launcher first on PATH; an empty script leaves none installed."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if script:
        launcher = bin_dir / ("open" if sys.platform == "darwin" else "xdg-open")
        launcher.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))


def _result(tmp_path: Path) -> TaskExecutionResult:
    return TaskExecutionResult(
        status="succeeded", message="Backup created.", output_paths=(tmp_path / "out/backup.pdf",)
    )


async def _open_from_result(app: EthernityApp, pilot: AppPilot, tmp_path: Path, name: str) -> None:
    screen = TaskResult(task="backup", title="Create backup", result=_result(tmp_path))
    app.query_one(TaskCanvas).present_document(screen)
    await pilot.pause()
    screen.query_one(f"#result-open-{name}", Button).press()


async def _open_result_folder(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> None:
    await _open_from_result(app, pilot, tmp_path, "folder")


async def _open_result_documents(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> None:
    await _open_from_result(app, pilot, tmp_path, "documents")


async def _open_last_output(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> None:
    app._last_execution_result = _result(tmp_path)
    command = next(
        command
        for command in app.get_system_commands(app.screen)
        if command.title == "Open output folder"
    )
    app.call_later(command.callback)


async def _open_settings_folder(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> None:
    await app.action_show_task("settings")
    await app.query_one(SettingsForm).show_group("Config file")
    await pilot.pause()
    app.query_one("#settings-open-config", Button).press()


async def _open_sample(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> None:
    app.query_one(TaskCanvas).select_step("print")
    await pilot.pause()
    app.query_one("#backup-design-preview", Button).press()


OpenAction = Callable[[EthernityApp, AppPilot, Path], Awaitable[None]]
OPEN_ACTIONS = {
    "result-folder": (_open_result_folder, "Opening output folder."),
    "result-documents": (_open_result_documents, "Opening generated documents."),
    "last-output": (_open_last_output, "Opening output folder."),
    "settings-folder": (_open_settings_folder, "Opening settings folder."),
    "design-sample": (_open_sample, None),
}


@pytest.mark.parametrize("script", ["", "exit 1", "exit 0"], ids=["missing", "failed", "started"])
@pytest.mark.parametrize("action", OPEN_ACTIONS)
def test_open_action_reports_the_viewer_outcome(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str, script: str
) -> None:
    open_action, success = OPEN_ACTIONS[action]
    _install_launcher(monkeypatch, tmp_path, script)
    monkeypatch.setattr(
        design_preview, "create_design_preview", lambda *_args: tmp_path / "sample.pdf"
    )

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await open_action(app, pilot, tmp_path)
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            notices = [(notice.severity, notice.message) for notice in app._notifications]

        if script == "exit 0":
            assert notices == ([("information", success)] if success else [])
        else:
            assert [severity for severity, _message in notices] == ["error"]
            assert "ould not open" in notices[0][1]

    asyncio.run(run())


def test_app_stays_usable_until_the_viewer_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    answer = tmp_path / "answer"
    _install_launcher(
        monkeypatch,
        tmp_path,
        f"while [ ! -e '{answer}' ]; do /bin/sleep 0.05; done\nexit 1",
    )
    monkeypatch.setattr(output_paths, "_VIEWER_START_SECONDS", 30)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await _open_settings_folder(app, pilot, tmp_path)
            await pilot.pause()
            await pilot.press("1")
            assert app.active_task == "backup"
            assert not app._notifications

            answer.touch()
            await wait_for_condition(
                pilot, lambda: bool(app._notifications), "viewer failure to be reported"
            )
            assert [notice.severity for notice in app._notifications] == ["error"]

    asyncio.run(run())
