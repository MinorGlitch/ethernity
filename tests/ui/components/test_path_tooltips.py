"""Paths reach labels and hover tooltips as literal text, never as markup."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widget import Widget
from textual.widgets import Input

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.static_text import PathLabel
from ethernity.app.widgets.workbench import WorkbenchStep, WorkbenchSteps
from ethernity.app.widgets.workflow.paths import DestinationEditor
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.presentation.models import DestinationBodyPresentation, WorkspaceAction
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition, wait_for_widget
from tests.support.widgets import WidgetApp

BRACKETED_PATH = "/tmp/a[/x]b/kit.pdf"
STYLED_PATH = "/tmp/a[red]b[/red]/kit.pdf"


async def _hover_tooltip(pilot: AppPilot, widget: Widget) -> str:
    """Hover like a user and return the text of the tooltip that opens."""
    assert await pilot.hover(widget)
    tooltip = pilot.app.screen.query_one("#textual-tooltip")
    await wait_for_condition(
        pilot, lambda: tooltip.display and bool(tooltip.region), "the tooltip to open"
    )
    lines = (tooltip.render_line(line).text.strip() for line in range(tooltip.region.height))
    # A long path wraps inside the tooltip.
    return "".join(lines)


def test_hovering_kit_output_shows_a_bracketed_path_hidden_by_the_summary() -> None:
    # The shortened label drops the bracketed folder, so only the tooltip holds it.
    path = Path("/tmp/a[/x]b") / "long-folder-name-in-the-middle" / "second-long-folder" / "kit.pdf"

    async def run() -> None:
        app = EthernityApp(kit_state=PrintKitTaskState(output_path=path))
        async with run_app_test(app, size=(100, 32), tooltips=True) as pilot:
            await pilot.press("6")
            label = await wait_for_widget(pilot, "#kit-output-value")
            assert "[/x]" not in label.render_line(0).text
            assert await _hover_tooltip(pilot, label) == str(path)

    asyncio.run(run())


@pytest.mark.parametrize("path", (BRACKETED_PATH, STYLED_PATH))
def test_kit_output_label_shows_a_bracketed_path_literally(path: str) -> None:
    async def run() -> None:
        app = EthernityApp(kit_state=PrintKitTaskState(output_path=Path(path)))
        async with run_app_test(app, size=(100, 32), tooltips=True) as pilot:
            await pilot.press("6")
            label = await wait_for_widget(pilot, "#kit-output-value")
            assert label.render_line(0).text.strip() == path
            assert await _hover_tooltip(pilot, label) == path

    asyncio.run(run())


@pytest.mark.parametrize("path", (BRACKETED_PATH, STYLED_PATH))
def test_hovering_destination_field_shows_a_bracketed_path(path: str) -> None:
    async def run() -> None:
        editor = DestinationEditor(
            DestinationBodyPresentation(
                display_path=path, action=WorkspaceAction("browse", "Browse...")
            ),
            id="destination",
        )
        app = WidgetApp(editor)
        async with run_app_test(app, size=(100, 32), tooltips=True) as pilot:
            assert await _hover_tooltip(pilot, editor.query_one(Input)) == path

    asyncio.run(run())


@pytest.mark.parametrize("path", (BRACKETED_PATH, STYLED_PATH))
def test_hovering_section_link_shows_a_bracketed_path_summary(path: str) -> None:
    async def run() -> None:
        steps = WorkbenchSteps()
        app = WidgetApp(steps)
        async with run_app_test(app, size=(120, 32), tooltips=True) as pilot:
            steps.sync((WorkbenchStep("output", "Save to", path),), "output", locked=False)
            await pilot.pause()
            assert await _hover_tooltip(pilot, steps.button_for("output")) == path

    asyncio.run(run())


def test_path_label_clears_its_tooltip_without_a_path() -> None:
    label = PathLabel()
    label.set_path(BRACKETED_PATH, "kit.pdf")
    assert str(label.tooltip) == BRACKETED_PATH
    label.set_path("", "Not selected")
    assert label.tooltip is None
