"""Presentation models refuse values that contradict each other."""

from dataclasses import replace

import pytest

from ethernity.tasks.presentation.models import (
    ChoicePresentation,
    CompositeBodyPartPresentation,
    CompositeBodyPresentation,
    InlineNoticePresentation,
    OptionsBodyPresentation,
    SelectFieldPresentation,
    SelectOptionPresentation,
    SourceBodyPresentation,
    StepPresentation,
    UnlockBodyPresentation,
    WorkflowPresentation,
    WorkspaceAction,
)


def _source_body() -> SourceBodyPresentation:
    return SourceBodyPresentation(
        primary_action=WorkspaceAction("load", "Load backup documents..."),
        secondary_actions=(WorkspaceAction("text", "Paste printed text..."),),
    )


def test_workflow_presentation_enforces_typed_step_invariants() -> None:
    with pytest.raises(ValueError, match="source action keys must be unique"):
        SourceBodyPresentation(
            primary_action=WorkspaceAction("load", "Load backup documents..."),
            secondary_actions=(WorkspaceAction("load", "Load exported data..."),),
        )
    with pytest.raises(ValueError, match="at most one"):
        UnlockBodyPresentation(
            methods=(
                ChoicePresentation("passphrase", "Passphrase", selected=True),
                ChoicePresentation("sheets", "Recovery sheets", selected=True),
            )
        )

    workflow = WorkflowPresentation(
        task_key="restore",
        title="Restore files",
        active_step="unlock",
        steps=(
            StepPresentation(
                "source",
                "Backup source",
                "4 scanned pages",
                _source_body(),
            ),
            StepPresentation(
                "unlock",
                "Unlock backup",
                "Passphrase required",
                UnlockBodyPresentation(),
                InlineNoticePresentation("Enter the backup passphrase.", tone="error"),
                "error",
            ),
        ),
        primary_action=WorkspaceAction("primary", "Review restore"),
    )

    assert workflow.active_step == "unlock"

    with pytest.raises(ValueError, match="must identify"):
        replace(workflow, active_step="missing")
    with pytest.raises(ValueError, match="must be visible"):
        replace(workflow, steps=(workflow.steps[0], replace(workflow.steps[1], visible=False)))


def test_select_and_composite_presentations_enforce_keyed_structure() -> None:
    paper = SelectFieldPresentation(
        "workspace-rebuild-paper",
        "Paper size",
        (
            SelectOptionPresentation("A4", "A4"),
            SelectOptionPresentation("LETTER", "Letter"),
        ),
        value="A4",
        allow_blank=False,
    )

    with pytest.raises(ValueError, match="value must identify an option"):
        replace(paper, value="LEGAL")
    with pytest.raises(ValueError, match="option keys must be unique"):
        replace(
            paper,
            options=(
                SelectOptionPresentation("A4", "First"),
                SelectOptionPresentation("A4", "Second"),
            ),
        )
    with pytest.raises(ValueError, match="option select keys must be unique"):
        OptionsBodyPresentation(selects=(paper, paper))
    with pytest.raises(ValueError, match="requires a selected value"):
        replace(paper, value=None)

    source = CompositeBodyPartPresentation("source", _source_body(), title="Backup documents")
    with pytest.raises(ValueError, match="part keys must be unique"):
        CompositeBodyPresentation(parts=(source, source))
    with pytest.raises(ValueError, match="at least one part"):
        CompositeBodyPresentation()
