"""Continuous forms for tasks that open an existing backup."""

from __future__ import annotations

from textual.app import ComposeResult

from ethernity.app.widgets.form import FormScroll
from ethernity.app.widgets.workflow.steps import WorkflowSection
from ethernity.app.workspaces.workspace_controls import BaseWorkspace
from ethernity.tasks.presentation.models import TaskPresentation, WorkflowPresentation


class DocumentWorkspace(BaseWorkspace):
    """Attach related controls to their section so they share visibility and focus."""

    def __init__(self, initial: WorkflowPresentation, *, id: str) -> None:
        super().__init__(id=id)
        if initial.task_key != self.task_key:
            raise ValueError("document form requires a matching task presentation")
        self.sections = {
            item.key: WorkflowSection(initial.task_key, item) for item in initial.steps
        }

    def compose(self) -> ComposeResult:
        with FormScroll(classes="task-workspace"):
            for key, section in self.sections.items():
                with section:
                    yield from self.section_options(key)

    def section_options(self, key: str) -> ComposeResult:
        return ()

    def update_presentation(self, presentation: TaskPresentation) -> None:
        workflow = presentation.workflow
        if workflow is None or workflow.task_key != self.task_key:
            raise ValueError("document form requires a matching task presentation")
        for item in workflow.steps:
            self.sections[item.key].section = item

    def focus_section(self, key: str) -> None:
        section = self.sections[key]
        if not section.display:
            section = self.sections["source"]
        section.focus_editor()
