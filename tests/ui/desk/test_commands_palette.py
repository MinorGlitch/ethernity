"""The command palette: what it offers, and the look into a new backup that it leads to."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.preferences import read_settings_file
from ethernity.app.desk.task_types import TaskModels
from tests.support.desk import Desk, desk, on_the_desk, open_desk
from tests.support.screens import BUILT_IN, open_settings

SECRET = "quincemarbleotter"
INSIDE = "Backup diagnostics"
WHAT_INSIDE_IS = "What the new backup will hold"


async def open_commands(opened: Desk) -> str:
    """Open the palette, and get what it offers."""
    await opened.press("ctrl+p")
    await opened.until(lambda: opened.sees("Search for commands", "Quit"), "the commands")
    await opened.settle()
    return opened.text


@asynccontextmanager
async def with_a_backup(
    folder: Path, *, marked: tuple[str, ...] = ("will.txt",), allowed: bool = True
) -> AsyncIterator[Desk]:
    """The desk with a new backup of one file, with a passphrase of the user's own."""
    (folder / "will.txt").write_text("the house goes to Ada")
    file = folder / "config.toml"
    file.write_text(
        BUILT_IN.replace("show_internals = false", f"show_internals = {str(allowed).lower()}")
    )
    tasks = TaskModels.fresh(read_settings_file(file).settings)
    tasks.backup.input_paths = [folder / name for name in marked]
    tasks.backup.passphrase = SECRET
    async with open_desk(DeskApp(tasks, settings_file=file), size=(120, 60)) as opened:
        yield opened


@on_the_desk
async def test_it_offers_to_quit_and_nothing_of_textuals_own() -> None:
    async with desk() as opened:
        offered = await open_commands(opened)
        assert "Close Ethernity" in offered
        # A picture could show a passphrase, and there is one theme.
        for words in ("Theme", "Screenshot", "Keys", "Maximize", INSIDE):
            assert words not in offered
        await opened.press("down", "enter")
        await opened.until(lambda: opened.closed, "the app to close")


@on_the_desk
async def test_a_changed_group_of_settings_can_be_put_back(tmp_path: Path) -> None:
    text = BUILT_IN.replace('size = "A4"', 'size = "Letter"').replace(
        "quiet = false", "quiet = true"
    )
    async with open_settings(tmp_path, text=text, size=(120, 60)) as settings:
        offered = await open_commands(settings.desk)
        titles = (
            "Put back: Paper",
            "Put back: In scripts, ethernity run",
            "Put everything back",
            "Copy the path of the settings file",
            "Show the settings file",
        )
        assert sorted(titles, key=offered.index) == list(titles)
        assert "Put back: New backups" not in offered
        await settings.press("escape")

        await settings.command("Put back: Paper")
        await settings.wait_until_saved("page_size", "A4")
        assert settings.saved("ui_quiet") is True


@on_the_desk
async def test_the_commands_of_settings_are_only_there(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        assert "Copy the path of the settings file" in await open_commands(settings.desk)
        await settings.press("escape", "escape")
        await settings.wait_to_see("backups that live on paper")
        assert "settings file" not in await open_commands(settings.desk)


@on_the_desk
async def test_the_path_of_the_settings_file_can_be_copied(tmp_path: Path) -> None:
    async with open_settings(tmp_path) as settings:
        await settings.command("Copy the path of the settings file")
        await settings.wait_to_see("Sent to the clipboard.")
        assert settings.desk.app.clipboard == str(settings.file)


@pytest.mark.parametrize("name", ["a[", "x[red]y"])
@on_the_desk
async def test_a_settings_folder_with_brackets_does_no_harm_in_the_commands(
    tmp_path: Path, name: str
) -> None:
    (tmp_path / name).mkdir()
    async with open_settings(tmp_path / name) as settings:
        await settings.command("Copy the path of the settings file")
        await settings.wait_to_see("Sent to the clipboard.")
        assert settings.desk.app.clipboard == str(settings.file)
        offered = await open_commands(settings.desk)
        assert "It goes to the clipboard" in offered
        # The path would be read as markup there, and shown without the words in brackets.
        assert "config.toml" not in offered.split("Copy the path")[1]


@pytest.mark.parametrize(
    "without", [{"allowed": False}, {"marked": ()}], ids=["the setting", "files"]
)
@on_the_desk
async def test_diagnostics_need_the_setting_and_files(
    tmp_path: Path, without: dict[str, object]
) -> None:
    async with with_a_backup(tmp_path, **without) as opened:
        assert INSIDE not in await open_commands(opened)


async def look_inside(opened: Desk) -> None:
    await open_commands(opened)
    await opened.type(INSIDE)
    # What was offered before the typing goes when the search has found something.
    await opened.until(
        lambda: opened.sees(WHAT_INSIDE_IS) and not opened.sees("Close Ethernity"), "what is found"
    )
    await opened.press("down", "enter")
    # The palette has the name too, but only the screen has it at its top.
    await opened.until(lambda: opened.sees("esc back", f"›  {INSIDE}"), INSIDE)


@on_the_desk
async def test_diagnostics_show_no_secret_and_lead_back(tmp_path: Path) -> None:
    async with with_a_backup(tmp_path) as opened:
        await opened.open_new_backup()
        await look_inside(opened)
        await opened.until(lambda: opened.sees("Input entries", "will.txt"), "what is in it")
        await opened.press("end")
        await opened.until(lambda: opened.sees("Signing Public Key"), "the end")
        whole = " ".join(str(label.visual) for label in opened.app.screen.query("Label"))
        for secret in (SECRET, "the house goes to Ada", SECRET.encode().hex()):
            assert secret not in whole
        assert "Private" not in whole and "Passphrase" not in whole

        await opened.press("escape")
        await opened.until(lambda: opened.open_task == "backup", "New backup")


@on_the_desk
async def test_a_backup_that_cannot_be_prepared_says_only_what_kind_of_error(
    tmp_path: Path,
) -> None:
    async with with_a_backup(tmp_path) as opened:
        (tmp_path / "will.txt").unlink()
        await look_inside(opened)
        await opened.until(lambda: opened.sees("The backup can't be prepared"), "the refusal")
        assert opened.sees("A file you marked is gone.")
        assert not opened.sees(str(tmp_path))


@on_the_desk
async def test_diagnostics_open_only_once(tmp_path: Path) -> None:
    async with with_a_backup(tmp_path) as opened:
        await look_inside(opened)
        await opened.until(lambda: opened.sees("Input entries"), "what is in it")
        await opened.press("ctrl+p")
        await opened.until(
            lambda: opened.sees("Search for commands", "Close Ethernity"), "the commands"
        )
        await opened.settle()
        assert WHAT_INSIDE_IS not in opened.text
        await opened.press("escape")

        await opened.press("escape")
        await opened.until(lambda: opened.sees("backups that live on paper"), "Home")
