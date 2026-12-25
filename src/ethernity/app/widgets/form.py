"""Shared form controls and measured popup choices."""

from __future__ import annotations

from textual import events
from textual.binding import Binding
from textual.containers import HorizontalGroup, VerticalGroup, VerticalScroll
from textual.widget import Widget
from textual.widgets import Button, Label

from ethernity.app.widgets.actions import button_min_width
from ethernity.app.widgets.form_select import FormSelect as FormSelect


class FormSection(VerticalGroup):
    """An open group of related fields with one heading and a section divider."""

    def __init__(
        self, title: str | Label, *children: Widget, id: str | None = None, first: bool = False
    ) -> None:
        heading = Label(title) if isinstance(title, str) else title
        heading.add_class("form-section-title")
        super().__init__(heading, *children, id=id, classes="first-section" if first else None)


class _FormControls(HorizontalGroup):
    """Keep edit actions beside readable values, moving them below only when necessary."""

    def on_resize(self, event: events.Resize) -> None:
        actions = [child for child in self.children if isinstance(child, Button) and child.display]
        required = sum(button_min_width(button) + 1 for button in actions)
        self.set_class(bool(actions) and event.size.width < required + 16, "stacked-controls")


class FormRow(HorizontalGroup):
    """A shared label column and adjacent controls, stacked in narrow terminals."""

    def __init__(
        self,
        label: str | Label,
        *controls: Widget,
        id: str | None = None,
        notice: Widget | None = None,
    ) -> None:
        label_widget = Label(label) if isinstance(label, str) else label
        label_widget.add_class("field-text", "form-label")
        self._controls = _FormControls(*controls, classes="form-controls")
        body = (
            self._controls
            if notice is None
            else VerticalGroup(self._controls, notice, classes="form-field")
        )
        super().__init__(label_widget, body, id=id)

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width < 60, "stacked")


class FormScroll(VerticalScroll, can_focus=False):
    """Let fields handle editing keys, then use arrows to move between controls."""

    def on_resize(self) -> None:
        # The form viewport settles after the shell and responsive rows resize.
        focused = self.screen.focused
        if focused is not None and self in focused.ancestors:
            self.call_after_refresh(focused.scroll_visible, animate=False, immediate=True)

    BINDINGS = [
        Binding("up", "app.move_up", "Previous control", show=False),
        Binding("down", "app.move_down", "Next control", show=False),
        Binding("left", "app.move_left", "Navigation", show=False),
        Binding("right", "app.move_right", "Workspace", show=False),
    ]
