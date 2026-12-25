"""Workflow step composition and navigation widgets."""

from __future__ import annotations

from textual.containers import VerticalGroup
from textual.reactive import var
from textual.widget import Widget

from ethernity.app.widgets.form import FormSection
from ethernity.app.widgets.workflow.controls import InlineNotice, child_id
from ethernity.app.widgets.workflow.editors import create_editor, sync_editor
from ethernity.tasks.presentation.models import (
    CompositeBodyPresentation,
    StepBodyPresentation,
    StepPresentation,
)

__all__ = [
    "CompositeStepBody",
    "WorkflowSection",
]


class CompositeStepBody(VerticalGroup):
    """Combine several groups of controls in one workflow step."""

    def __init__(
        self,
        presentation: CompositeBodyPresentation,
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        self._presentation = presentation
        self._parts = tuple(
            create_editor(
                child_id(id, part.key),
                part.body,
            )
            for part in presentation.parts
        )
        self._sections = tuple(
            FormSection(part.title, widget)
            for widget, part in zip(self._parts, presentation.parts, strict=True)
        )
        super().__init__(
            *self._sections,
            id=id,
            classes=classes,
        )
        for widget, section in zip(self._parts, self._sections, strict=True):
            section.display = widget.display

    def mark_first(self) -> None:
        self._sections[0].add_class("first-section")

    def sync_presentation(self, presentation: CompositeBodyPresentation) -> None:
        if tuple(part.key for part in self._presentation.parts) != tuple(
            part.key for part in presentation.parts
        ):
            raise ValueError("composite body part keys cannot change after composition")
        for previous, current in zip(
            self._presentation.parts,
            presentation.parts,
            strict=True,
        ):
            if previous.body.kind != current.body.kind:
                raise ValueError("composite body part kinds cannot change after composition")
        for widget, section, previous, current in zip(
            self._parts, self._sections, self._presentation.parts, presentation.parts, strict=True
        ):
            if current.body != previous.body:
                sync_editor(widget, current.body)
                section.display = widget.display
        self._presentation = presentation


class WorkflowSection(VerticalGroup):
    """Keep each editor mounted. Only the task decides whether it applies."""

    section: var[StepPresentation | None] = var(None, init=False)

    def __init__(self, task: str, initial: StepPresentation) -> None:
        self.step_key = initial.key
        prefix = f"{task}-{initial.key}"
        self.editor = _body_widget(prefix, initial.body)
        self.issue = InlineNotice(classes="workflow-step-issue")
        if isinstance(self.editor, CompositeStepBody):
            content = self.editor
            if initial.key == "source":
                content.mark_first()
        else:
            content = FormSection(initial.title, self.editor, first=initial.key == "source")
        super().__init__(content, self.issue, id=f"workflow-{prefix}")
        self.section = initial

    def watch_section(self, previous: StepPresentation | None, section: StepPresentation) -> None:
        if section.key != self.step_key:
            raise ValueError("section keys cannot change after composition")
        self.display = section.visible
        self.issue.sync_presentation(section.issue)
        if previous is not None and previous.body != section.body:
            _sync_body_widget(self.editor, section.body)

    def focus_editor(self) -> None:
        for control in self.editor.query("*"):
            if control.focusable and all(node.display for node in control.ancestors_with_self):
                control.focus(scroll_visible=False)
                self.scroll_visible(top=True, animate=False, immediate=True)
                control.scroll_visible(animate=False, immediate=True)
                return


def _body_widget(widget_prefix: str, body: StepBodyPresentation) -> Widget:
    widget_id = f"workflow-{widget_prefix}-body"
    if isinstance(body, CompositeBodyPresentation):
        return CompositeStepBody(body, id=widget_id)
    return create_editor(widget_id, body)


def _sync_body_widget(widget: Widget, body: StepBodyPresentation) -> None:
    if isinstance(widget, CompositeStepBody) and isinstance(body, CompositeBodyPresentation):
        widget.sync_presentation(body)
    elif not isinstance(body, CompositeBodyPresentation):
        sync_editor(widget, body)
    else:
        raise ValueError("workflow step body kind cannot change after composition")
