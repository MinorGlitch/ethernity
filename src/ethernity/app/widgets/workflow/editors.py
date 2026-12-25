"""Construct and update the typed editors shared by document forms."""

from __future__ import annotations

from textual.widget import Widget

from ethernity.app.widgets.workflow.options import OptionsEditor, QuorumEditor
from ethernity.app.widgets.workflow.paths import DestinationEditor, PathSelectionEditor
from ethernity.app.widgets.workflow.source import SourceChooser
from ethernity.app.widgets.workflow.unlock import UnlockEditor
from ethernity.tasks.presentation.models import (
    ControlBodyPresentation,
    DestinationBodyPresentation,
    OptionsBodyPresentation,
    PathSelectionBodyPresentation,
    QuorumBodyPresentation,
    SourceBodyPresentation,
    UnlockBodyPresentation,
)


def create_editor(
    widget_id: str | None,
    body: ControlBodyPresentation,
) -> Widget:
    if isinstance(body, SourceBodyPresentation):
        return SourceChooser(body, id=widget_id)
    if isinstance(body, UnlockBodyPresentation):
        return UnlockEditor(body, id=widget_id)
    if isinstance(body, PathSelectionBodyPresentation):
        return PathSelectionEditor(body, id=widget_id)
    if isinstance(body, DestinationBodyPresentation):
        return DestinationEditor(body, id=widget_id)
    if isinstance(body, QuorumBodyPresentation):
        return QuorumEditor(body, id=widget_id)
    return OptionsEditor(body, id=widget_id)


def sync_editor(widget: Widget, body: ControlBodyPresentation) -> None:
    if isinstance(widget, SourceChooser) and isinstance(body, SourceBodyPresentation):
        widget.sync_presentation(body)
    elif isinstance(widget, UnlockEditor) and isinstance(body, UnlockBodyPresentation):
        widget.sync_presentation(body)
    elif isinstance(widget, PathSelectionEditor) and isinstance(
        body, PathSelectionBodyPresentation
    ):
        widget.sync_presentation(body)
    elif isinstance(widget, DestinationEditor) and isinstance(body, DestinationBodyPresentation):
        widget.sync_presentation(body)
    elif isinstance(widget, QuorumEditor) and isinstance(body, QuorumBodyPresentation):
        widget.sync_presentation(body)
    elif isinstance(widget, OptionsEditor) and isinstance(body, OptionsBodyPresentation):
        widget.sync_presentation(body)
    else:
        raise ValueError("workflow step body kind cannot change after composition")
