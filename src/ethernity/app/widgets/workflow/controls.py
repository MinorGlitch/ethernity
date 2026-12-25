"""Workflow controls and presentation synchronization."""

from __future__ import annotations

from typing import Generic, TypeVar

from textual.binding import Binding
from textual.containers import VerticalGroup
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, RadioButton, RadioSet, Static

from ethernity.app.widgets.actions import ResponsiveActions
from ethernity.app.widgets.static_text import update_static_text
from ethernity.tasks.presentation.models import (
    ChoicePresentation,
    InlineNoticePresentation,
    OptionsBodyPresentation,
    PathSelectionBodyPresentation,
    WorkspaceAction,
)

__all__ = [
    "ActionEditor",
    "EditorValueChanged",
    "WorkspaceActionGroup",
    "workspace_action_button",
    "InlineNotice",
    "KeyedRadioSet",
    "WorkspaceActionRequested",
    "WorkflowIntegerInput",
    "child_id",
    "post_workspace_action",
    "sync_action",
    "sync_static",
]


class WorkspaceActionRequested(Message):
    """One action event shared by every workflow editor."""

    def __init__(self, control: Widget, action: WorkspaceAction) -> None:
        super().__init__()
        self._control = control
        self.action = action

    @property
    def control(self) -> Widget:
        return self._control


def post_workspace_action(
    control: Widget,
    event: Button.Pressed,
    buttons: tuple[Button, ...],
    actions: tuple[WorkspaceAction, ...],
) -> None:
    """Post the action paired with a button from a stable presentation tuple."""

    try:
        index = buttons.index(event.button)
    except ValueError:
        return
    event.stop()
    control.post_message(WorkspaceActionRequested(control, actions[index]))


class InlineNotice(Static):
    """A literal, non-color-only status message with one presentation owner."""

    _TONES = ("info", "warning", "error", "success")

    def __init__(
        self,
        notice: InlineNoticePresentation | None = None,
        *,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", id=id, classes=classes, markup=False)
        self.sync_presentation(notice)

    def sync_presentation(self, notice: InlineNoticePresentation | None) -> None:
        active_tone = notice.tone if notice is not None and notice.message else None
        self.update_classes({f"notice-{tone}": tone == active_tone for tone in self._TONES})
        if notice is None or not notice.message:
            self.display = False
            update_static_text(self, "")
            return
        self.display = True
        label = {
            "info": "Note",
            "warning": "Warning",
            "error": "Error",
            "success": "Success",
        }[notice.tone]
        update_static_text(self, f"{label}: {notice.message}")


class WorkflowIntegerInput(Input):
    """Numeric input that keeps the app's j/k control traversal."""

    BINDINGS = [
        Binding("j", "app.move_down", "Next control", show=False, priority=True),
        Binding("k", "app.move_up", "Previous control", show=False, priority=True),
    ]


class ChoiceButton(RadioButton):
    """Keep the chosen option unambiguous in monochrome and while moving focus."""

    BUTTON_LEFT = " "
    BUTTON_RIGHT = " "
    BUTTON_INNER = "○"

    def watch_value(self) -> None:
        self.BUTTON_INNER = "●" if self.value else "○"
        super().watch_value()


class KeyedRadioSet(RadioSet):
    """Native RadioSet adapter that retains option keys and supports no selection."""

    def __init__(
        self,
        choices: tuple[ChoicePresentation, ...],
        *,
        id: str | None,
        classes: str = "workflow-choice-set workspace-control",
        button_id_prefix: str | None = None,
        empty_classes: str = "workflow-choice-empty",
        routes_to_app: bool = False,
    ) -> None:
        self.routes_to_app = routes_to_app
        self._empty_button = ChoiceButton(
            "",
            value=not any(choice.selected for choice in choices),
            disabled=True,
            classes=empty_classes,
        )
        self._buttons = {
            choice.key: ChoiceButton(
                Content.from_text(choice.label, markup=False),
                id=(f"{button_id_prefix}-{choice.key}" if button_id_prefix is not None else None),
                value=choice.selected,
                disabled=not choice.enabled,
                tooltip=choice.description or None,
            )
            for choice in choices
        }
        super().__init__(
            self._empty_button,
            *self._buttons.values(),
            id=id,
            classes=classes,
            compact=True,
        )

    def on_mount(self) -> None:
        # RadioSet puts its cursor on the first enabled button in its own, later mount handler.
        self.call_later(self._show_cursor_on_pressed)

    def _show_cursor_on_pressed(self) -> None:
        if self.pressed_button is not None:
            self._move_cursor(self.pressed_button)

    @property
    def selected_key(self) -> str | None:
        return next((key for key, button in self._buttons.items() if button.value), None)

    def key_for_button(self, button: RadioButton) -> str | None:
        return next((key for key, candidate in self._buttons.items() if candidate is button), None)

    def sync_choices(self, choices: tuple[ChoicePresentation, ...]) -> None:
        if tuple(self._buttons) != tuple(choice.key for choice in choices):
            raise ValueError("radio choice keys cannot change after composition")

        selected = next((choice.key for choice in choices if choice.selected), None)
        for choice in choices:
            button = self._buttons[choice.key]
            label = Content.from_text(choice.label, markup=False)
            if button.label != label:
                button.label = label
            button.disabled = not choice.enabled
            button.tooltip = choice.description or None

        target = self._empty_button if selected is None else self._buttons[selected]
        if target.value:
            # The user may be moving the cursor; only a changed selection takes it along.
            return
        with self.prevent(RadioSet.Changed):
            target.value = True
        if self.is_mounted:
            self._move_cursor(target)

    def _move_cursor(self, target: RadioButton) -> None:
        """Step to the button; RadioSet has no public way to set its cursor directly."""
        if target.disabled:
            return
        for _ in self._buttons:
            if target.has_class("-selected"):
                return
            self.action_next_button()


def sync_static(widget: Static, value: str) -> None:
    widget.display = bool(value)
    update_static_text(widget, value)


def sync_action(button: Button, action: WorkspaceAction | None) -> None:
    button.display = action is not None and action.visible
    if action is None:
        button.label = Content.from_text("", markup=False)
        button.disabled = True
    else:
        button.label = Content.from_text(action.label, markup=False)
        button.disabled = not action.enabled
    if isinstance(button.parent, ResponsiveActions):
        button.parent.reflow()


def child_id(owner_id: str | None, suffix: str) -> str | None:
    return f"{owner_id}-{suffix}" if owner_id is not None else None


_Editor = TypeVar("_Editor", bound=Widget)


class EditorValueChanged(Message, Generic[_Editor]):
    def __init__(self, editor: _Editor, value: str) -> None:
        super().__init__()
        self.editor = editor
        self.value = value

    @property
    def control(self) -> _Editor:
        return self.editor


class WorkspaceActionGroup(ResponsiveActions):
    """Buttons created from one stable sequence of local workspace actions."""

    def __init__(self, actions: tuple[WorkspaceAction, ...]) -> None:
        self.buttons = tuple(
            Button(
                Content.from_text(action.label, markup=False),
                id=action.key,
                classes="workspace-control",
            )
            for action in actions
        )
        super().__init__(*self.buttons, classes="workflow-actions")


_ActionPresentation = TypeVar(
    "_ActionPresentation", OptionsBodyPresentation, PathSelectionBodyPresentation
)


class ActionEditor(VerticalGroup, Generic[_ActionPresentation]):
    """Workflow editor with shared action buttons and a trailing notice."""

    def __init__(
        self,
        presentation: _ActionPresentation,
        *children: Widget,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        self._presentation = presentation
        self._actions = WorkspaceActionGroup(presentation.actions)
        self._notice = InlineNotice(presentation.notice)
        super().__init__(
            *children,
            self._actions,
            self._notice,
            id=id,
            classes=classes,
        )
        self.sync_presentation(presentation)

    def sync_presentation(self, presentation: _ActionPresentation) -> None:
        raise NotImplementedError

    @property
    def _action_buttons(self) -> tuple[Button, ...]:
        return self._actions.buttons

    def action_presentations(self) -> tuple[WorkspaceAction, ...]:
        return self._presentation.actions

    def on_button_pressed(self, event: Button.Pressed) -> None:
        post_workspace_action(self, event, self._action_buttons, self.action_presentations())


def workspace_action_button(owner_id: str | None) -> Button:
    return Button("", id=child_id(owner_id, "action"), classes="workspace-control")
