"""Focus after the final review closes for an edit or cannot be prepared."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Button
from textual.worker import Worker

from ethernity.app import task_view
from ethernity.app.application import EthernityApp
from ethernity.app.widgets.review_task import TaskReview
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_result import TaskResult
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.task_types import TaskKey
from tests.support.app import run_app_test
from tests.support.pilot import (
    wait_for_condition,
    wait_for_focus,
    wait_for_review_preparation,
    wait_for_widget,
)

pytestmark = pytest.mark.usefixtures("isolated_app_settings")

UNKNOWN_CONTROL = "#control-that-does-not-exist"


def _ready_app(tmp_path: Path, *, config_path: Path | None = None) -> EthernityApp:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    scans = [tmp_path / "scan.pdf"]
    return EthernityApp(
        backup_state=BackupTaskState(
            config_path=config_path, input_paths=[source], output_dir=tmp_path / "documents"
        ),
        restore_state=RestoreTaskState(
            config_path=config_path,
            source_paths=scans,
            passphrase="test-only phrase",
            output_path=tmp_path / "recovered",
        ),
        add_files_state=AddFilesTaskState(
            source_paths=scans,
            input_paths=[source],
            passphrase="test-only phrase",
            allow_stale_head=True,
            output_dir=tmp_path / "update",
        ),
        replace_recovery_docs_state=ReplaceRecoveryDocsTaskState(
            source_paths=scans,
            passphrase="test-only phrase",
            allow_stale_head=True,
            output_dir=tmp_path / "sheets",
        ),
    )


async def _press_review_edit(app: EthernityApp, pilot: Pilot, section: str) -> None:
    await pilot.press("ctrl+r")
    await wait_for_review_preparation(pilot)
    edit = next(
        button
        for button in app.query_one(TaskReview).query(Button).results(Button)
        if (button.id or "").startswith(f"review-edit-{section}-")
    )
    edit.focus()
    await wait_for_focus(pilot, edit)
    await pilot.press("enter")
    await wait_for_condition(
        pilot, lambda: app.query_one(TaskCanvas).document is None, "the review to close"
    )
    await pilot.pause()


@pytest.mark.parametrize("size", [(80, 24), (120, 32)])
@pytest.mark.parametrize(
    ("task", "section", "selector"),
    [
        ("backup", "signature", "#workspace-backup-signing-key-mode"),
        ("restore", "authentication", "#workspace-restore-auth-policy"),
        ("replace_recovery_docs", "signature", "#workspace-replace-signing-key-select"),
    ],
)
def test_review_edit_focuses_the_edited_control(
    task: TaskKey, section: str, selector: str, size: tuple[int, int], tmp_path: Path
) -> None:
    async def run() -> None:
        app = _ready_app(tmp_path)
        async with run_app_test(app, size=size) as pilot:
            await app._show_task(task)
            await _press_review_edit(app, pilot, section)
            control = app.query_one(selector)
            await wait_for_focus(pilot, control)
            # Nothing queued behind the edit may move focus again.
            await pilot.pause(0.1)
            assert app.focused is control

    asyncio.run(run())


def test_review_edit_without_an_editor_focuses_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ignore_section(_app: EthernityApp, _section: str) -> None:
        return

    monkeypatch.setattr(EthernityApp, "_edit_section", ignore_section)

    async def run() -> None:
        app = _ready_app(tmp_path)
        async with run_app_test(app, size=(120, 32)) as pilot:
            await _press_review_edit(app, pilot, "files")
            await wait_for_focus(pilot, app.query_one("#workspace-backup-files"))

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (120, 32)])
@pytest.mark.parametrize(
    ("task", "selector"),
    [
        ("backup", "#canvas-primary"),
        ("backup", "#workspace-backup-paper-size"),
        ("restore", "#canvas-primary"),
        ("restore", "#workflow-restore-source-body-load"),
    ],
)
def test_failed_review_preparation_returns_focus(
    task: TaskKey, selector: str, size: tuple[int, int], tmp_path: Path
) -> None:
    config_path = tmp_path / "broken.toml"
    config_path.write_text("this is not valid TOML =\n")

    async def run() -> None:
        app = _ready_app(tmp_path, config_path=config_path)
        async with run_app_test(app, size=size, notifications=True) as pilot:
            await app._show_task(task)
            await pilot.pause()
            control = app.query_one(selector)
            control.focus()
            await wait_for_focus(pilot, control)
            await pilot.press("ctrl+r")
            await wait_for_condition(
                pilot,
                lambda: any(
                    "could not prepare the review" in n.message for n in app._notifications
                ),
                "the preparation error",
            )
            assert app.query_one(TaskCanvas).document is None
            await wait_for_focus(pilot, control)

    asyncio.run(run())


def test_source_view_worker_does_not_describe_the_passphrase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        app = _ready_app(tmp_path)
        workers: list[Worker[object]] = []
        start_worker = app.run_worker

        def record_worker(*args: Any, **kwargs: Any) -> Worker[object]:
            worker = start_worker(*args, **kwargs)
            workers.append(worker)
            return worker

        monkeypatch.setattr(app, "run_worker", record_worker)
        async with run_app_test(app, size=(120, 32)) as pilot:
            await app._show_task("restore")
            app.refresh_task_view()
            await pilot.pause()
            assert "source-view" in {worker.group for worker in workers}
            for worker in workers:
                assert "test-only phrase" not in worker.description
                assert "test-only phrase" not in repr(worker)

    asyncio.run(run())


def test_unknown_issue_selector_focuses_the_task_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_view, "issue_focus_selector", lambda _task, _issue: UNKNOWN_CONTROL)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 32)) as pilot:
            await app._show_task("restore")
            app.query_one("#canvas-primary").focus()
            await pilot.press("ctrl+r")
            await wait_for_focus(pilot, app.query_one("#workflow-restore-source-body-load"))

    asyncio.run(run())


def test_unknown_section_selector_focuses_the_task_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        task_view, "blocker_focus_selector", lambda _task, _section: UNKNOWN_CONTROL
    )

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 32)) as pilot:
            await app._show_task("restore")
            app.query_one(TaskCanvas).present_document(
                TaskResult(
                    task="restore",
                    title="Restore files",
                    result=TaskExecutionResult(status="failed", message="Restore failed."),
                    return_section="authentication",
                )
            )
            await wait_for_widget(pilot, "#result-return")
            await pilot.press("enter")
            await wait_for_focus(pilot, app.query_one("#workflow-restore-source-body-load"))

    asyncio.run(run())
