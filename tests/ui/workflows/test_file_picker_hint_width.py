"""The hint in an empty file picker fits on one line in a small terminal."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Static

from ethernity.app.application import EthernityApp
from ethernity.app.screens.file_picker import FilePickerMode, FilePickerScreen
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_visible


@pytest.mark.usefixtures("isolated_app_settings")
@pytest.mark.parametrize(
    "mode,hint",
    [
        (
            FilePickerMode.OPEN_PATHS,
            "Click a file to add it, or highlight a folder and choose Add folder.",
        ),
        (FilePickerMode.OPEN_FILES, "Select at least one file."),
        (FilePickerMode.OPEN_DIRECTORY, "Highlight a folder, then choose Use folder."),
    ],
)
def test_empty_picker_hint_fits_one_line_at_80_columns(
    tmp_path: Path, mode: FilePickerMode, hint: str
) -> None:
    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(80, 24)) as pilot:
            picker = FilePickerScreen(title="Choose", prompt="Browse.", root=tmp_path, mode=mode)
            await app.push_screen(picker)
            await pilot.pause()
            feedback = picker.query_one("#file-picker-error", Static)
            await wait_for_visible(pilot, feedback)
            assert feedback.region.height == 1
            assert feedback.render_line(0).text.strip() == hint

    asyncio.run(run())
