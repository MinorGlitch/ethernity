"""The file picker shows hints and errors where the user can see them."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Input, Static

from ethernity.app.application import EthernityApp
from ethernity.app.screens.file_picker import FilePickerMode, FilePickerScreen
from tests.support.app import AppPilot, run_app_test
from tests.support.pilot import wait_for_visible

SIZES = ((60, 20), (80, 24), (120, 32))


def _picker(root: Path, mode: FilePickerMode, selected: tuple[Path, ...] = ()) -> FilePickerScreen:
    return FilePickerScreen(
        title="Choose files",
        prompt="Paste a path or browse.",
        root=root,
        mode=mode,
        selected_paths=selected,
        save_name="kit.pdf" if mode == FilePickerMode.SAVE_FILE else "",
    )


async def _complete(pilot: AppPilot, picker: FilePickerScreen, value: str) -> Static:
    location = picker.query_one("#file-picker-location", Input)
    location.focus()
    location.value = value
    await pilot.pause()
    await pilot.press("ctrl+space")
    await pilot.pause()
    return picker.query_one("#file-picker-error", Static)


def _rendered(feedback: Static) -> str:
    lines = (feedback.render_line(line).text.strip() for line in range(feedback.region.height))
    return " ".join(lines).strip()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize(
    "mode,with_selection",
    (
        (FilePickerMode.OPEN_PATHS, False),
        (FilePickerMode.OPEN_PATHS, True),
        (FilePickerMode.SAVE_FILE, False),
    ),
)
def test_completion_lists_matches_and_then_reports_errors(
    tmp_path: Path, size: tuple[int, int], mode: FilePickerMode, with_selection: bool
) -> None:
    for name in ("alpha-one.txt", "alpha-two.txt", "beta.txt"):
        (tmp_path / name).touch()
    selected = (tmp_path / "beta.txt",) if with_selection else ()

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=size) as pilot:
            picker = _picker(tmp_path, mode, selected)
            await app.push_screen(picker)
            await pilot.pause()

            feedback = await _complete(pilot, picker, "alpha-")
            await wait_for_visible(pilot, feedback)
            assert _rendered(feedback) == "Matches: alpha-one.txt, alpha-two.txt"
            hint_style = feedback.rich_style
            assert not hint_style.bold

            feedback = await _complete(pilot, picker, "gamma")
            await wait_for_visible(pilot, feedback)
            assert _rendered(feedback) == "No matching file or folder."
            assert feedback.rich_style.bold
            assert feedback.rich_style.color != hint_style.color

            feedback = await _complete(pilot, picker, "alpha-")
            assert _rendered(feedback) == "Matches: alpha-one.txt, alpha-two.txt"
            assert feedback.rich_style == hint_style

            # Actions stay reachable while the hint is open.
            actions = picker.query_one("#file-picker-actions")
            assert picker.query_one("#file-picker-modal").region.contains_region(actions.region)
            assert feedback.region.bottom <= actions.region.y

    asyncio.run(run())


@pytest.mark.parametrize("size", SIZES)
def test_open_picker_explains_how_to_select_until_something_is_selected(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    file = tmp_path / "notes.txt"
    file.touch()

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=size) as pilot:
            picker = _picker(tmp_path, FilePickerMode.OPEN_FILES)
            await app.push_screen(picker)
            await pilot.pause()
            feedback = picker.query_one("#file-picker-error", Static)
            await wait_for_visible(pilot, feedback)
            assert _rendered(feedback) == "Select at least one file."

            picker.set_selected_paths((file,))
            await pilot.pause()
            assert not feedback.display

    asyncio.run(run())
