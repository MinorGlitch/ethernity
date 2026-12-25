"""Paths and error text in notifications are shown as written, square brackets included."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets._toast import Toast

from ethernity.app import application
from ethernity.app.application import EthernityApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.settings import SettingsTaskState
from tests.support.app import AppPilot, run_app_test

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


@pytest.fixture(params=["closing tag", "opening tag"])
def bracketed_folder(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    parts = {"closing tag": ("scans[", "x]"), "opening tag": ("scans", "[old]")}
    folder = tmp_path.joinpath(*parts[request.param])
    folder.mkdir(parents=True)
    return folder


def _shown_text(app: EthernityApp) -> str:
    return "\n".join(str(toast.render()) for toast in app.screen.query(Toast))


def test_folder_that_cannot_be_opened_is_named_as_written(
    monkeypatch: pytest.MonkeyPatch, bracketed_folder: Path
) -> None:
    def refuse(folder: Path) -> None:
        raise OSError(f"no viewer for {folder}")

    monkeypatch.setattr(application, "open_folder", refuse)

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            app._last_execution_result = TaskExecutionResult(
                status="succeeded",
                message="Backup created.",
                output_paths=(bracketed_folder / "backup.pdf",),
            )
            app.action_open_output_folder()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert f"no viewer for {bracketed_folder}" in _shown_text(app)

    asyncio.run(run())


async def _save_changed_setting(app: EthernityApp, pilot: AppPilot) -> None:
    app.settings_controller.apply_text("qr_chunk_size", "1024")
    await pilot.pause()


def test_settings_write_error_names_the_file_as_written(bracketed_folder: Path) -> None:
    config_path = bracketed_folder / "config.toml"
    config_path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    settings = SettingsTaskState.from_current(config_path)

    async def run() -> None:
        app = EthernityApp(settings_state=settings)
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            # A folder in place of the settings file makes the real save fail.
            config_path.unlink()
            config_path.mkdir()
            await _save_changed_setting(app, pilot)
            assert app.settings_state.save_status == "Save failed"
            assert repr(str(config_path)) in _shown_text(app)

    asyncio.run(run())


def test_failed_settings_result_is_shown_as_written(
    monkeypatch: pytest.MonkeyPatch, bracketed_folder: Path
) -> None:
    message = f"Could not write {bracketed_folder}"
    monkeypatch.setattr(
        SettingsTaskState,
        "execute",
        lambda _self: TaskExecutionResult(status="failed", message=message),
    )

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await _save_changed_setting(app, pilot)
            assert message in _shown_text(app)

    asyncio.run(run())


def test_kept_settings_file_is_named_as_written(bracketed_folder: Path) -> None:
    config_path = bracketed_folder / "config.toml"
    config_path.write_text('[page\nsize = "A5"\n', encoding="utf-8")
    settings = SettingsTaskState.from_current(config_path)

    async def run() -> None:
        app = EthernityApp(settings_state=settings)
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            await _save_changed_setting(app, pilot)
            assert app.settings_state.save_status == "Saved"
            assert f"{config_path}.invalid" in _shown_text(app)

    asyncio.run(run())


@pytest.mark.parametrize("choice", ["plain[/x]", "plain[old]"])
def test_rejected_setting_lists_the_choices_as_written(choice: str) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 40), notifications=True) as pilot:
            app.settings_state.options = {"render_styles": (choice,)}
            assert not app.settings_controller.apply_text("render_style", "missing")
            await pilot.pause()
            assert f"Use one of: {choice}." in _shown_text(app)

    asyncio.run(run())
