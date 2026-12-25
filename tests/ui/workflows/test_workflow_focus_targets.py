"""Every control a task sends focus to must exist in that task's form."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from textual.widgets import Select

from ethernity.app.application import EthernityApp
from ethernity.app.screens.edit_field import EditFieldScreen
from ethernity.app.widgets.workflow.unlock import UnlockEditor
from ethernity.app.workflow_registry import WORKFLOWS, WorkflowDefinition, workflow_definition
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.task_types import TaskKey
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_focus, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


def _focus_targets(definition: WorkflowDefinition) -> Iterator[tuple[str, str]]:
    yield "initial_focus", definition.initial_focus
    for section, selector in definition.section_focus:
        yield f"section {section}", selector
    for code, selector in definition.issue_focus:
        yield f"issue {code}", selector
    # A string output editor names a setting, not a control.
    for name in ("primary_editor", "passphrase_editor"):
        editor = getattr(definition, name)
        if isinstance(editor, str):
            yield name, editor
    if definition.unlock_selector is not None:
        yield "unlock methods", f"{definition.unlock_selector}-methods"


@pytest.mark.parametrize("task", [definition.key for definition in WORKFLOWS])
def test_registered_focus_targets_are_mounted_and_focusable(task: TaskKey) -> None:
    definition = workflow_definition(task)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40)) as pilot:
            await pilot.press(definition.shortcut)
            await wait_for_condition(pilot, lambda: app.active_task == task, f"{task} to open")
            form = app.query_one(f"#{definition.workspace_id or 'canvas-settings-workspace'}")
            unresolved = {}
            for name, selector in _focus_targets(definition):
                matches = list(form.query(selector))
                if len(matches) != 1 or not matches[0].can_focus:
                    unresolved[name] = (selector, matches)
            assert unresolved == {}
            if definition.unlock_selector is not None:
                assert isinstance(form.query_one(definition.unlock_selector), UnlockEditor)

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_review_without_the_replaced_sheets_focuses_the_unlock_methods(
    size: tuple[int, int], tmp_path: Path
) -> None:
    async def run() -> None:
        app = EthernityApp(
            replace_recovery_docs_state=ReplaceRecoveryDocsTaskState(
                source_paths=[tmp_path / "scan.pdf"],
                passphrase="test-only phrase",
                allow_stale_head=True,
                output_dir=tmp_path / "sheets",
            )
        )
        async with run_app_test(app, size=size) as pilot:
            await pilot.press("5")
            app.query_one("#workspace-replace-passphrase-select", Select).value = "replace"
            await wait_for_widget(pilot, "#edit-field-input")
            assert isinstance(app.screen, EditFieldScreen)
            await pilot.press("1", "enter")
            await wait_for_condition(
                pilot,
                lambda: app.replace_recovery_docs_state.passphrase_replacement_count == 1,
                "the replacement count to be saved",
            )

            await pilot.click("#canvas-primary")

            await wait_for_focus(
                pilot, app.query_one("#workflow-replace_recovery_docs-unlock-body-methods")
            )
            assert app.workflow_ui_states["replace_recovery_docs"].active_step == "unlock"

    asyncio.run(run())
