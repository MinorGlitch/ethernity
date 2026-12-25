"""A newly shown unlock choice starts with its cursor on the method in use."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import RadioButton, RadioSet

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.workbench import WorkbenchSteps
from ethernity.app.widgets.workflow.controls import KeyedRadioSet
from ethernity.app.widgets.workflow.unlock import UnlockEditor
from ethernity.tasks.presentation.models import ChoicePresentation
from ethernity.tasks.restore import RestoreTaskState
from tests.support.app import run_app_test
from tests.support.workflow_widgets import WorkflowWidgetHarness


@pytest.mark.usefixtures("isolated_app_settings")
@pytest.mark.parametrize("key", ["enter", "space"])
def test_choosing_the_method_in_use_keeps_the_recovery_sheets(key: str) -> None:
    async def run() -> None:
        app = EthernityApp(
            restore_state=RestoreTaskState(
                source_paths=[Path("root.pdf")],
                recovery_documents=[Path("sheet.pdf")],
            )
        )
        async with run_app_test(app, size=(80, 24)) as pilot:
            await pilot.press("2")
            await pilot.click(app.query_one(WorkbenchSteps).button_for("unlock"))
            unlock = app.query_one("#workflow-restore-unlock-body", UnlockEditor)
            assert unlock.selected_method == "recovery_documents"
            unlock.query_one(RadioSet).focus()
            await pilot.press(key)
            await pilot.pause()

            assert app.restore_state.recovery_documents == [Path("sheet.pdf")]
            assert unlock.selected_method == "recovery_documents"

    asyncio.run(run())


@pytest.mark.parametrize(
    "selected,expected",
    [("a", "a"), ("b", "b"), ("c", "c"), (None, "a")],
)
def test_first_cursor_is_on_the_selected_choice(selected: str | None, expected: str) -> None:
    async def run() -> None:
        radio = KeyedRadioSet(
            tuple(ChoicePresentation(key, key, selected=key == selected) for key in "abc"),
            id="choices",
        )
        async with run_app_test(WorkflowWidgetHarness(radio)) as pilot:
            await pilot.pause()
            cursor = radio.query_one("RadioButton.-selected", RadioButton)
            assert radio.key_for_button(cursor) == expected
            assert radio.selected_key == selected

    asyncio.run(run())
