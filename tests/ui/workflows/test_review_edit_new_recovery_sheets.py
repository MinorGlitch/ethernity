"""Changing the new recovery sheets from the update review."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Button, Input

from ethernity.app.application import EthernityApp
from ethernity.app.screens.edit_field import EditFieldScreen
from ethernity.app.widgets.review_task import TaskReview
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.tasks.add_files import AddFilesTaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_focus, wait_for_review_preparation, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings", "accept_backup_documents")


@pytest.fixture
def accept_backup_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review the selected files without reading real backup documents."""

    def prepare_review(self: AddFilesTaskState, *, force: bool = False) -> None:
        del self, force

    monkeypatch.setattr(AddFilesTaskState, "prepare_review", prepare_review)


def _app(tmp_path: Path) -> EthernityApp:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    return EthernityApp(
        add_files_state=AddFilesTaskState(
            source_paths=[tmp_path / "scan.pdf"],
            input_paths=[source],
            passphrase="test-only phrase",
            allow_stale_head=True,
            output_dir=tmp_path / "update",
        )
    )


async def _edit_recovery_sheets_from_review(app: EthernityApp, pilot: Pilot) -> TaskReview:
    await pilot.press("3", "ctrl+r")
    await wait_for_review_preparation(pilot)
    review = app.query_one(TaskReview)
    edit = next(
        button
        for button in review.query(Button).results(Button)
        if (button.id or "").startswith("review-edit-recovery-")
    )
    edit.focus()
    await wait_for_focus(pilot, edit)
    await pilot.press("enter")
    await wait_for_widget(pilot, "#edit-field-input")
    assert isinstance(app.screen, EditFieldScreen)
    return review


def test_edit_opens_the_sheet_editor_and_reviews_the_new_value(tmp_path: Path) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(100, 32)) as pilot:
            original = await _edit_recovery_sheets_from_review(app, pilot)
            field = app.screen.query_one("#edit-field-input", Input)
            assert field.value == "off"

            field.value = "2/4"
            await pilot.press("enter")

            await wait_for_widget(pilot, "#review-execute")
            assert app.query_one(TaskReview) is not original
            state = app.add_files_state
            assert state.create_recovery_sheets
            assert (state.recovery_threshold, state.recovery_sheet_count) == (2, 4)

    asyncio.run(run())


def test_cancelled_sheet_edit_returns_to_an_unchanged_review(tmp_path: Path) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(100, 32)) as pilot:
            initial = app.add_files_state.model_dump_json()
            await _edit_recovery_sheets_from_review(app, pilot)

            await pilot.press("escape")

            await wait_for_widget(pilot, "#review-execute")
            assert isinstance(app.query_one(TaskCanvas).document, TaskReview)
            assert app.add_files_state.model_dump_json() == initial

    asyncio.run(run())
