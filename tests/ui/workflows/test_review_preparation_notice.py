"""A failed review preparation reports its error as plain text, whatever the path contains."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.content import Content
from textual.widgets._toast import Toast

from ethernity.app.application import EthernityApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.settings import SettingsTaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition, wait_for_review_preparation

pytestmark = pytest.mark.usefixtures("isolated_app_settings")


@pytest.mark.parametrize("folders", [("cfg[", "x]"), ("cfg", "[old]")])
def test_unreadable_settings_file_in_a_bracketed_folder_is_reported(
    tmp_path: Path, folders: tuple[str, str]
) -> None:
    folder = tmp_path.joinpath(*folders)
    folder.mkdir(parents=True)
    config = folder / "config.toml"
    config.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    source = tmp_path / "notes.txt"
    source.write_text("notes", encoding="utf-8")

    async def run() -> None:
        app = EthernityApp(settings_state=SettingsTaskState.from_current(config))
        async with run_app_test(app, size=(120, 36), notifications=True) as pilot:
            app.backup_state.input_paths.append(source)
            app.backup_state.output_dir = tmp_path / "out"
            app.refresh_task_view()
            await pilot.pause()
            # A folder where the settings file was makes reading it fail.
            config.unlink()
            config.mkdir()

            await pilot.press("ctrl+r")
            await wait_for_review_preparation(pilot)
            await wait_for_condition(pilot, lambda: bool(app.screen.query(Toast)), "the notice")
            content = app.screen.query_one(Toast).render()
            assert isinstance(content, Content)
            assert content.plain.startswith("Ethernity could not prepare the review: ")
            for name in folders:
                assert name in content.plain

    asyncio.run(run())
