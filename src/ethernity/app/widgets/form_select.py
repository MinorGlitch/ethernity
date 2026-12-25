"""Keep Textual 8's private overlay adapter isolated from form layout and editing."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypeVar, cast

from rich.console import RenderableType
from textual.app import ComposeResult
from textual.binding import Binding
from textual.visual import Padding, Visual
from textual.widgets import Select
from textual.widgets._select import NoSelection, SelectCurrent, SelectOverlay
from textual.widgets.option_list import Option

SelectValue = TypeVar("SelectValue")
_NOT_PRESENTED = object()


class FormSelectOverlay(SelectOverlay):
    """Include choice padding in native option measurement, painting and hit testing."""

    COMPONENT_CLASSES = {"popup-choice"}

    def _get_visual(self, option: Option) -> Visual:
        # Textual 8 measures the prompt but omits vertical option component padding.
        # Pad the visual instead, preserving the original prompt for type-to-search.
        return Padding(
            super()._get_visual(option), self.get_component_styles("popup-choice").padding
        )


class FormSelect(Select[SelectValue], inherit_bindings=False):
    """Padded native choices; open explicitly and leave the whole field with Tab."""

    BINDINGS = [
        Binding("enter,space", "show_overlay", "Choose", show=False),
        Binding("tab", "leave(1)", "Next control", show=False),
        Binding("shift+tab", "leave(-1)", "Previous control", show=False),
    ]

    _presented_value: object = _NOT_PRESENTED
    _presented_options: tuple[tuple[RenderableType, SelectValue], ...] | None = None

    def sync_value(self, value: SelectValue | NoSelection) -> None:
        """Apply model changes without overwriting an unprocessed user selection."""
        if value == self._presented_value:
            return
        self._presented_value = value
        with self.prevent(Select.Changed):
            if self.value != value:
                self.value = value
            else:
                # A changed option list may relabel the already selected value.
                self.mutate_reactive(Select.value)

    def restore_value(self) -> None:
        """Drop a user selection that was handled but not accepted."""
        if self._presented_value is _NOT_PRESENTED:
            return
        with self.prevent(Select.Changed):
            self.value = cast(SelectValue | NoSelection, self._presented_value)

    def sync_options(self, options: Iterable[tuple[RenderableType, SelectValue]]) -> None:
        options = tuple(options)
        if options == self._presented_options:
            return
        self._presented_options = options
        self._presented_value = _NOT_PRESENTED
        with self.prevent(Select.Changed):
            self.set_options(options)

    def compose(self) -> ComposeResult:
        yield SelectCurrent(self.prompt)
        yield FormSelectOverlay(type_to_search=self._type_to_search).data_bind(
            compact=Select.compact
        )

    def action_leave(self, direction: int) -> None:
        self.expanded = False
        # Anchor traversal on the field, not its temporary option-list child.
        self.screen.set_focus(self, scroll_visible=False)
        if direction > 0:
            self.screen.focus_next()
        else:
            self.screen.focus_previous()
