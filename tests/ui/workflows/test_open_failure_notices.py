"""Notices about a failed open show the reported path as it is, even after the page closes."""

from __future__ import annotations

import asyncio
import errno
import sys
from pathlib import Path

import pytest
from textual.content import Content
from textual.widgets import Button
from textual.widgets._toast import Toast

from ethernity.app import output_paths
from ethernity.app.application import EthernityApp
from ethernity.app.widgets import design_preview, settings_form, task_result
from ethernity.app.widgets.settings_form import SettingsForm
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_result import TaskResult
from ethernity.tasks.models import TaskExecutionResult
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition

pytestmark = pytest.mark.usefixtures("isolated_app_settings")

BRACKETED_FOLDERS = ("a[/x]b", "a[red]b[/red]")


async def _show_result(app: EthernityApp, pilot: AppPilot, tmp_path: Path) -> TaskResult:
    result = TaskResult(
        task="backup",
        title="Create backup",
        result=TaskExecutionResult(
            status="succeeded",
            message="Backup created.",
            output_paths=(tmp_path / "out/backup.pdf",),
        ),
    )
    app.query_one(TaskCanvas).present_document(result)
    await pilot.pause()
    return result


async def _notice_text(app: EthernityApp, pilot: AppPilot) -> str:
    await pilot.pause()
    await app.workers.wait_for_complete()
    await wait_for_condition(pilot, lambda: bool(app.screen.query(Toast)), "the notice to open")
    content = app.screen.query_one(Toast).render()
    assert isinstance(content, Content)
    return content.plain


@pytest.mark.parametrize("folder", BRACKETED_FOLDERS)
@pytest.mark.parametrize("action", ("documents", "folder", "settings"))
def test_failed_open_shows_a_bracketed_path_literally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str, folder: str
) -> None:
    error = OSError(errno.EACCES, "Permission denied", f"/tmp/{folder}")

    def fail(_paths: object) -> None:
        raise error

    monkeypatch.setattr(task_result, "open_documents", fail)
    monkeypatch.setattr(task_result, "open_folder", fail)
    monkeypatch.setattr(settings_form, "open_folder", fail)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            if action == "settings":
                await app.action_show_task("settings")
                await app.query_one(SettingsForm).show_group("Config file")
                await pilot.pause()
                app.query_one("#settings-open-config", Button).press()
            else:
                result = await _show_result(app, pilot, tmp_path)
                result.query_one(f"#result-open-{action}", Button).press()
            assert (await _notice_text(app, pilot)).endswith(f": {error}")

    asyncio.run(run())


@pytest.mark.parametrize("folder", BRACKETED_FOLDERS)
def test_failed_sample_shows_its_bracketed_cache_folder_literally(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    error = OSError(errno.EACCES, "Permission denied", f"/tmp/{folder}")

    def fail(*_args: object) -> Path:
        raise error

    monkeypatch.setattr(design_preview, "create_design_preview", fail)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            app.query_one(TaskCanvas).select_step("print")
            await pilot.pause()
            app.query_one("#backup-design-preview", Button).press()
            text = await _notice_text(app, pilot)
            assert text == f"Could not open design preview: {error}"

    asyncio.run(run())


@pytest.mark.skipif(sys.platform == "win32", reason="uses a POSIX launcher script")
@pytest.mark.parametrize("action", ("documents", "folder"))
def test_viewer_failure_is_reported_after_the_result_page_closes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    bin_dir, started, answer = tmp_path / "bin", tmp_path / "started", tmp_path / "answer"
    bin_dir.mkdir()
    launcher = bin_dir / ("open" if sys.platform == "darwin" else "xdg-open")
    launcher.write_text(
        f"#!/bin/sh\n: > '{started}'\n"
        f"while [ ! -e '{answer}' ]; do /bin/sleep 0.05; done\nexit 1\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(output_paths, "_VIEWER_START_SECONDS", 30)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            result = await _show_result(app, pilot, tmp_path)
            try:
                result.query_one(f"#result-open-{action}", Button).press()
                await wait_for_condition(pilot, started.exists, "the viewer to start")
                result.query_one("#result-close", Button).press()
                await wait_for_condition(
                    pilot, lambda: not result.is_attached, "the result page to close"
                )
                assert not app._notifications
            finally:
                answer.touch()
            await wait_for_condition(
                pilot, lambda: bool(app._notifications), "the viewer failure to be reported"
            )
            assert [notice.severity for notice in app._notifications] == ["error"]

    asyncio.run(run())
