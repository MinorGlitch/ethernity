"""Section links for task forms and settings."""

from __future__ import annotations

from dataclasses import dataclass

from textual.app import ComposeResult
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Static

from ethernity.tasks.presentation.models import TaskPresentation


@dataclass(frozen=True, slots=True)
class WorkbenchStep:
    key: str
    label: str
    summary: str = ""
    severity: str = "none"


def workbench_steps(presentation: TaskPresentation) -> tuple[WorkbenchStep, ...]:
    """Use task presentations for step status; navigation owns no validation rules."""
    if presentation.workflow is not None:
        steps = tuple(
            WorkbenchStep(
                step.key,
                {
                    "source": "Source",
                    "unlock": "Unlock",
                    "recovery": "Recovery",
                    "target": "Version",
                    "destination": "Save to",
                    "output": "Save to",
                }.get(step.key, step.title),
                step.summary,
                step.severity,
            )
            for step in presentation.workflow.steps
            if step.visible
        )
    elif presentation.task_key == "backup":
        groups = {group.key: group for group in presentation.workspace_groups}
        steps = tuple(
            WorkbenchStep(
                key,
                label,
                groups[group_key].status_summary,
            )
            for key, label, group_key in (
                ("files", "Files", "files"),
                ("recovery", "Recovery", "recovery"),
                ("print", "Print setup", "destination"),
            )
        )
    elif presentation.task_key == "kit":
        steps = (
            WorkbenchStep("kit", "PDF file"),
            WorkbenchStep("layout", "Print setup"),
            WorkbenchStep("qr", "QR codes"),
        )
    else:
        return ()
    return (*steps, WorkbenchStep("review", "Review"))


class WorkbenchSteps(Widget):
    """Jump to a section without replacing its editor."""

    class Selected(Message):
        def __init__(self, key: str) -> None:
            super().__init__()
            self.key = key

    def __init__(self, *, id: str | None = None, title: str = "") -> None:
        super().__init__(id=id)
        self._title = title
        self._steps: tuple[WorkbenchStep, ...] = ()
        self._selection: tuple[str, bool] | None = None

    def compose(self) -> ComposeResult:
        if self._title:
            yield Static(self._title, id="workbench-step-title", markup=False)
        # The workflow registry bounds the number of decisions. Unused slots stay hidden.
        for index in range(8):
            yield Button("", id=f"workbench-step-{index}")

    def sync(self, steps: tuple[WorkbenchStep, ...], active: str, *, locked: bool) -> None:
        if len(steps) > 8:
            raise ValueError("workbench supports at most eight visible steps")
        selection = (active, locked)
        if self._steps == steps and self._selection == selection:
            return
        self._selection = selection
        self._steps = steps
        for index, button in enumerate(self.query(Button)):
            button.display = index < len(steps)
            if index >= len(steps):
                continue
            step = steps[index]
            content = Content.from_text(step.label, markup=False)
            if button.label != content:
                button.label = content
                button.refresh(layout=True)
            button.tooltip = Content.from_text(step.summary or step.label, markup=False)
            became_active = step.key == active and not button.has_class("active-step")
            button.update_classes(
                {
                    "active-step": step.key == active,
                    "step-error": step.severity == "error",
                    "step-warning": step.severity == "warning",
                }
            )
            button.disabled = locked
            if became_active:
                self.call_after_refresh(button.scroll_visible, animate=False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        index = list(self.query(Button)).index(event.button)
        if index < len(self._steps):
            self.post_message(self.Selected(self._steps[index].key))

    def highlight_section(self, key: str) -> None:
        if self._selection is not None:
            self.sync(self._steps, key, locked=self._selection[1])

    def button_for(self, key: str) -> Button:
        index = next(index for index, step in enumerate(self._steps) if step.key == key)
        return self.query_one(f"#workbench-step-{index}", Button)
