"""Cancelling a dialog leaves the control that opened it on the saved choice."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Select

from ethernity.app.application import EthernityApp
from ethernity.app.screens.edit_field import EditFieldScreen
from ethernity.app.screens.file_picker import FilePickerScreen
from ethernity.app.widgets.collapsible import AppCollapsible
from ethernity.app.widgets.passphrase_input import PassphraseInput
from ethernity.app.widgets.workflow.controls import KeyedRadioSet
from ethernity.app.widgets.workflow.unlock import UnlockEditor
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_condition

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


async def _choose(app: EthernityApp, pilot: AppPilot, select: Select, position: int) -> None:
    """Pick one option with the keyboard, counting from the top of the list."""
    for parent in select.ancestors:
        if isinstance(parent, AppCollapsible):
            parent.collapsed = False
    await pilot.pause()
    select.focus()
    await pilot.press("enter")
    assert select.expanded
    await pilot.press("home", *(["down"] * position), "enter")


@pytest.mark.parametrize(
    ("task_key", "selector", "position", "saved", "dialog"),
    [
        ("2", "#workspace-restore-signature-source", 1, "auto", FilePickerScreen),
        ("2", "#workspace-restore-signature-source", 2, "auto", FilePickerScreen),
        ("3", "#workspace-add-files-signature-source", 1, "auto", FilePickerScreen),
        ("3", "#workspace-add-files-signature-source", 2, "auto", FilePickerScreen),
        ("4", "#workspace-rebuild-signature-source", 1, "auto", FilePickerScreen),
        ("4", "#workspace-rebuild-signature-source", 2, "auto", FilePickerScreen),
        ("5", "#workspace-replace-signing-key-select", 2, "off", EditFieldScreen),
        ("5", "#workspace-replace-signing-key-select", 3, "off", EditFieldScreen),
        ("5", "#workspace-replace-passphrase-select", 1, "create", EditFieldScreen),
    ],
)
def test_cancelled_dropdown_returns_to_saved_choice_and_opens_again(
    task_key: str, selector: str, position: int, saved: str, dialog: type
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press(task_key)
            select = app.query_one(selector, Select)
            assert select.value == saved
            for _ in range(2):
                await _choose(app, pilot, select, position)
                assert isinstance(app.screen, dialog)
                await pilot.press("escape")
                assert app.screen is app.screen_stack[0]
                assert select.value == saved

    asyncio.run(run())


def test_cancel_keeps_the_saved_signature_file(tmp_path: Path) -> None:
    async def run() -> None:
        signature = tmp_path / "auth.txt"
        signature.write_text("AUTH")
        app = EthernityApp(restore_state=RestoreTaskState(auth_text_file=signature))
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("2")
            select = app.query_one("#workspace-restore-signature-source", Select)
            await _choose(app, pilot, select, 2)
            assert isinstance(app.screen, FilePickerScreen)
            await pilot.press("escape")
            assert select.value == "text"
            assert app.restore_state.auth_text_file == signature

    asyncio.run(run())


def test_blank_replacement_count_returns_to_saved_choice() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("5")
            select = app.query_one("#workspace-replace-signing-key-select", Select)
            await _choose(app, pilot, select, 3)
            assert isinstance(app.screen, EditFieldScreen)
            await pilot.press("enter")
            assert app.screen is app.screen_stack[0]
            assert app.replace_recovery_docs_state.signing_key_replacement_count is None
            assert select.value == "off"

    asyncio.run(run())


def test_accepted_dropdown_dialog_keeps_the_new_choice() -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("5")
            select = app.query_one("#workspace-replace-passphrase-select", Select)
            await _choose(app, pilot, select, 1)
            await pilot.press("1", "enter")
            assert app.replace_recovery_docs_state.passphrase_replacement_count == 1
            assert select.value == "replace"

    asyncio.run(run())


@pytest.mark.parametrize("steps", [1, 2])
@pytest.mark.parametrize("passphrase", ["secret", None])
def test_cancelled_unlock_picker_returns_to_saved_method(
    steps: int, passphrase: str | None
) -> None:
    async def run() -> None:
        app = EthernityApp(restore_state=RestoreTaskState(passphrase=passphrase))
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("2")
            editor = app.query_one("#workflow-restore-unlock-body", UnlockEditor)
            field = editor.query_one(PassphraseInput)
            radio = editor.query_one(KeyedRadioSet)
            saved = "passphrase" if passphrase else None
            for _ in range(2):
                radio.focus()
                while not list(radio.query("RadioButton"))[1].has_class("-selected"):
                    await pilot.press("up")
                await pilot.press(*(["down"] * steps), "enter")
                assert isinstance(app.screen, FilePickerScreen)
                await pilot.press("escape")
                assert app.restore_state.passphrase == passphrase
                assert editor.selected_method == saved
                assert field.display is (saved == "passphrase")

    asyncio.run(run())


def test_clear_task_hides_the_passphrase_field() -> None:
    async def run() -> None:
        app = EthernityApp(
            rebuild_state=RebuildTaskState(source_paths=[Path("scan.pdf")], passphrase="secret")
        )
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("4")
            editor = app.query_one("#workflow-rebuild-unlock-body-unlock", UnlockEditor)
            field = editor.query_one(PassphraseInput)
            await wait_for_condition(pilot, lambda: field.display, "the saved passphrase")
            app.action_clear_task()
            await pilot.pause()
            assert app.rebuild_state.passphrase is None
            assert editor.selected_method is None
            assert not field.display

    asyncio.run(run())


def test_replacement_signing_choice_survives_cancel_from_its_change_button() -> None:
    async def run() -> None:
        state = ReplaceRecoveryDocsTaskState(
            create_signing_key_recovery=True, signing_key_replacement_count=2
        )
        app = EthernityApp(replace_recovery_docs_state=state)
        async with run_app_test(app, size=(120, 48)) as pilot:
            await pilot.press("5")
            select = app.query_one("#workspace-replace-signing-key-select", Select)
            assert select.value == "replace"
            app.query_one("#workspace-replace-signing-key-count").focus()
            await pilot.press("enter")
            assert isinstance(app.screen, EditFieldScreen)
            await pilot.press("escape")
            assert select.value == "replace"

    asyncio.run(run())
