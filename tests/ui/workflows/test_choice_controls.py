"""Radio cursors and typed dropdown searches land on the intended choice."""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import RadioButton, Select

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.workflow.controls import KeyedRadioSet
from ethernity.app.widgets.workflow.options import OptionsEditor
from ethernity.tasks.presentation.models import (
    ChoicePresentation,
    OptionsBodyPresentation,
    SelectFieldPresentation,
    SelectOptionPresentation,
)
from tests.support.app import run_app_test
from tests.support.workflow_widgets import WorkflowWidgetHarness


def _choices(selected: str | None) -> tuple[ChoicePresentation, ...]:
    return tuple(ChoicePresentation(key, key, selected=key == selected) for key in ("a", "b", "c"))


def _cursor(radio: KeyedRadioSet) -> str | None:
    return radio.key_for_button(radio.query_one("RadioButton.-selected", RadioButton))


@pytest.mark.usefixtures("isolated_app_settings")
def test_enter_after_clear_keeps_the_recommended_backup() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 32)) as pilot:
            radio = app.query_one("#workspace-backup-recovery-method", KeyedRadioSet)
            radio.focus()
            await pilot.press("down", "enter")
            assert app.backup_state.recovery_method == "single_phrase"

            app.action_clear_task()
            await pilot.pause()
            assert radio.selected_key == "recommended_shards"
            radio.focus()
            await pilot.press("enter")

            assert app.backup_state.recovery_method == "recommended_shards"
            assert radio.selected_key == "recommended_shards"

    asyncio.run(run())


def test_unchanged_selection_leaves_a_moved_cursor_alone() -> None:
    async def run() -> None:
        radio = KeyedRadioSet(_choices("a"), id="choices")
        async with run_app_test(WorkflowWidgetHarness(radio)) as pilot:
            radio.focus()
            await pilot.press("down", "down")
            assert _cursor(radio) == "c"
            radio.sync_choices(_choices("a"))
            await pilot.pause()
            assert _cursor(radio) == "c"
            radio.sync_choices(_choices("b"))
            await pilot.pause()
            assert _cursor(radio) == "b"
            assert radio.selected_key == "b"

    asyncio.run(run())


def test_option_dropdown_finds_choices_by_typing() -> None:
    async def run() -> None:
        editor = OptionsEditor(
            OptionsBodyPresentation(
                selects=(
                    SelectFieldPresentation(
                        "design",
                        "Design",
                        (
                            SelectOptionPresentation("one", "Alpha [bold]"),
                            SelectOptionPresentation("two", "Beta"),
                            SelectOptionPresentation("three", "Gamma"),
                        ),
                        value="one",
                    ),
                )
            ),
            id="options",
        )
        app = WorkflowWidgetHarness(editor)
        async with run_app_test(app) as pilot:
            app.query_one("#design").focus()
            await pilot.press("enter", "g", "a", "enter")
            assert app.option_selects == [("design", "three")]

    asyncio.run(run())


@pytest.mark.usefixtures("isolated_app_settings")
@pytest.mark.parametrize(
    ("task_key", "selector"),
    [("4", "#workspace-rebuild-paper"), ("5", "#workspace-replace-paper")],
)
def test_paper_dropdown_finds_a_size_by_typing(task_key: str, selector: str) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press(task_key)
            select = app.query_one(selector, Select)
            assert select.value == "A4"
            select.focus()
            await pilot.press("enter", "l", "e", "t", "enter")
            assert select.value == "LETTER"

    asyncio.run(run())
