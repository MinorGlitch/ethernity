"""What the app itself does around its screens: notices, and commands for the screen in front."""

from __future__ import annotations

from pathlib import Path

from ethernity.app.desk.app import DeskApp, TaskModels
from ethernity.tasks.settings import read_settings_file
from tests.support.desk import desk, open_desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_settings import BUILT_IN


@on_the_desk
async def test_the_notice_about_a_broken_settings_file_does_not_lie_over_settings(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text("this is not a settings file")
    async with desk(settings_file=broken) as opened:
        await opened.until(lambda: opened.sees("You see the built-in"), "the notice")
        await opened.press("comma")
        # Settings says it itself, at its top.
        await opened.until(lambda: opened.sees("so these are the built-in"), "Settings")
        await opened.settle()
        assert not opened.sees("You see the built-in")


@on_the_desk
async def test_diagnostics_are_not_offered_while_they_are_open(tmp_path: Path) -> None:
    (tmp_path / "will.txt").write_text("the house goes to Ada")
    file = tmp_path / "config.toml"
    file.write_text(BUILT_IN.replace("show_internals = false", "show_internals = true"))
    tasks = TaskModels.fresh(read_settings_file(file).settings)
    tasks.backup.input_paths = [tmp_path / "will.txt"]
    async with open_desk(DeskApp(tasks, settings_file=file), size=(120, 60)) as opened:
        await opened.press("ctrl+p")
        await opened.until(lambda: opened.sees("Backup diagnostics"), "the command")
        await opened.type("Backup diagnostics")
        await opened.press("down", "enter")
        await opened.until(lambda: opened.sees("Input entries"), "the diagnostics")
        await opened.press("ctrl+p")
        await opened.until(lambda: opened.sees("Search for commands", "Close Ethernity"), "all")
        await opened.settle()
        assert not opened.sees("What the new backup will hold")
