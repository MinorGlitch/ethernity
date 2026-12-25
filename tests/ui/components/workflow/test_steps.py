"""Workflow step composition and navigation behavior."""

import asyncio
from dataclasses import replace

import pytest
from textual.containers import VerticalGroup
from textual.widgets import Button, Input, RadioSet, Static

from ethernity.app.widgets.workflow.options import OptionsEditor
from ethernity.app.widgets.workflow.source import SourceChooser
from ethernity.app.widgets.workflow.steps import (
    CompositeStepBody,
    WorkflowSection,
)
from ethernity.tasks.presentation.models import (
    ChoicePresentation,
    CompositeBodyPartPresentation,
    CompositeBodyPresentation,
    DestinationBodyPresentation,
    InlineNoticePresentation,
    OptionsBodyPresentation,
    StepPresentation,
    UnlockBodyPresentation,
    WorkspaceAction,
)
from tests.support.app import run_app_test
from tests.support.workflow_widgets import (
    WorkflowWidgetHarness,
    sample_restore_workflow,
    sample_source_body,
)


@pytest.mark.parametrize("focus_before_layout", [False, True])
def test_workflow_sections_preserve_editors_and_focus_their_first_control(
    focus_before_layout: bool,
) -> None:
    async def run() -> None:
        workflow = sample_restore_workflow(
            active_step="source",
            steps=(
                StepPresentation(
                    "source",
                    "Backup source",
                    "Choose a source",
                    sample_source_body(),
                ),
                StepPresentation(
                    "unlock",
                    "Unlock backup",
                    "Waiting for source",
                    UnlockBodyPresentation(
                        methods=(ChoicePresentation("passphrase", "Passphrase", selected=True),)
                    ),
                ),
                StepPresentation(
                    "destination",
                    "Destination",
                    "Waiting for unlock",
                    DestinationBodyPresentation(),
                ),
            ),
        )
        stack = VerticalGroup(
            *(WorkflowSection(workflow.task_key, item) for item in workflow.steps)
        )
        app = WorkflowWidgetHarness(stack)
        async with run_app_test(app, size=(80, 24)) as pilot:
            steps = list(stack.query(WorkflowSection))
            bodies = [step.editor for step in steps]

            assert [body.display for body in bodies] == [True, True, True]
            assert steps[0].region.height > 0
            assert steps[1].region.height > 0
            assert all(not step.can_focus for step in steps)

            steps[0].focus_editor()
            await pilot.pause()
            assert app.focused is stack.query_one("#workflow-restore-source-body-load", Button)
            assert steps[2].display

            updated = replace(
                workflow,
                active_step="unlock",
                steps=(
                    replace(workflow.steps[0], summary="4 scanned pages"),
                    replace(
                        workflow.steps[1],
                        summary="Passphrase required",
                        issue=InlineNoticePresentation(
                            "Enter the backup passphrase.",
                            tone="error",
                        ),
                        severity="error",
                    ),
                    workflow.steps[2],
                ),
            )
            for panel, item in zip(steps, updated.steps, strict=True):
                panel.section = item
            if not focus_before_layout:
                await pilot.pause()
            steps[1].focus_editor()
            await pilot.pause()

            assert all(step.display for step in steps)
            assert [step.editor for step in steps] == bodies
            assert not stack.query(".workflow-step-heading")
            assert app.focused is stack.query_one(
                "#workflow-restore-unlock-body RadioSet", RadioSet
            )
            await pilot.press("tab")
            assert app.focused is stack.query_one("#workflow-restore-unlock-body Input", Input)
            assert "Enter the backup passphrase" in str(
                steps[1].query_one(".workflow-step-issue", Static).content
            )
            assert app.focused.region.bottom <= 24

    asyncio.run(run())


def test_composite_step_body_keeps_keyed_parts_mounted_and_enforces_kinds() -> None:
    async def run() -> None:
        trust = OptionsBodyPresentation(
            actions=(WorkspaceAction("accept", "Use these scans", visible=False),)
        )
        body = CompositeBodyPresentation(
            parts=(
                CompositeBodyPartPresentation(
                    "source", sample_source_body(), title="Backup documents"
                ),
                CompositeBodyPartPresentation("trust", trust, title="Backup version"),
            )
        )
        composite = CompositeStepBody(body, id="combined")
        app = WorkflowWidgetHarness(composite)
        async with run_app_test(app, size=(80, 24)) as pilot:
            source = composite.query_one("#combined-source", SourceChooser)
            trust_editor = composite.query_one("#combined-trust", OptionsEditor)

            assert source.display
            assert not trust_editor.display
            assert composite.region.bottom <= 24

            updated = replace(
                body,
                parts=(
                    body.parts[0],
                    replace(
                        body.parts[1],
                        body=replace(
                            trust,
                            actions=(WorkspaceAction("accept", "Use these scans"),),
                        ),
                    ),
                ),
            )
            composite.sync_presentation(updated)
            await pilot.pause()

            assert trust_editor.display

            with pytest.raises(ValueError, match="part keys cannot change"):
                composite.sync_presentation(
                    replace(
                        updated,
                        parts=(updated.parts[0], replace(updated.parts[1], key="freshness")),
                    )
                )
            with pytest.raises(ValueError, match="part kinds cannot change"):
                composite.sync_presentation(
                    replace(
                        updated,
                        parts=(
                            updated.parts[0],
                            replace(updated.parts[1], body=DestinationBodyPresentation()),
                        ),
                    )
                )

    asyncio.run(run())


def test_hidden_optional_section_stays_mounted_and_can_be_disclosed() -> None:
    async def run() -> None:
        workflow = sample_restore_workflow(
            active_step="source",
            steps=(
                StepPresentation("source", "Backup", "Loaded", sample_source_body()),
                StepPresentation(
                    "target",
                    "Version",
                    "Newest supplied version",
                    OptionsBodyPresentation(),
                    visible=False,
                ),
                StepPresentation(
                    "destination",
                    "Save to",
                    "Choose folder",
                    DestinationBodyPresentation(),
                ),
            ),
        )
        stack = VerticalGroup(
            *(WorkflowSection(workflow.task_key, item) for item in workflow.steps)
        )
        app = WorkflowWidgetHarness(stack)
        async with run_app_test(app, size=(80, 24)) as pilot:
            target = stack.query_one("#workflow-restore-target", WorkflowSection)
            assert target is not None and not target.display
            assert not stack.query_one("#workflow-restore-destination").disabled
            target.section = replace(workflow.steps[1], visible=True)
            await pilot.pause()
            assert target.display

    asyncio.run(run())
