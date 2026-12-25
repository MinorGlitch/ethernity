"""Every task opens from Home into its own screen, and leads back there."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.open_desk import OpenDesk
from tests.support.desk import Desk, desk
from tests.support.desk_backup import on_the_desk

CLAIM = "backups that live on paper"
KEYS = {
    "r": "restore",
    "a": "add_files",
    "s": "replace_recovery_docs",
    "b": "rebuild",
    "k": "kit",
    "comma": "settings",
}
NAMES = {
    "restore": "Restore",
    "add_files": "Add files",
    "replace_recovery_docs": "Replace sheets",
    "rebuild": "Rebuild",
}


async def is_home(opened: Desk) -> None:
    await opened.until(lambda: opened.sees(CLAIM), "Home")


async def is_open(opened: Desk, task: str) -> None:
    await opened.until(lambda: opened.open_task == task and opened.sees("esc home"), task)


@pytest.mark.parametrize(("key", "task"), KEYS.items())
@on_the_desk
async def test_a_task_opens_from_home_and_esc_leaves_it(key: str, task: str) -> None:
    async with desk() as opened:
        await opened.press(key)
        await is_open(opened, task)
        await opened.press("escape")
        await is_home(opened)


@pytest.mark.parametrize(("key", "task"), KEYS.items())
@on_the_desk
async def test_help_over_a_task_leads_back_to_it(key: str, task: str) -> None:
    async with desk() as opened:
        await opened.press(key)
        await is_open(opened, task)
        await opened.press_at_once("question_mark", "question_mark")
        await opened.until(lambda: opened.shows_help and opened.sees("esc back"), "the help")
        await opened.press("escape")
        await is_open(opened, task)


@on_the_desk
async def test_help_from_home_leads_home() -> None:
    async with desk() as opened:
        await opened.press("question_mark")
        await opened.until(lambda: opened.shows_help and opened.sees("esc home"), "the help")
        await opened.press("escape")
        await is_home(opened)


@pytest.mark.parametrize(("task", "name"), NAMES.items())
@on_the_desk
async def test_a_click_goes_from_one_task_of_an_opened_backup_to_another(
    task: str, name: str
) -> None:
    async with desk() as opened:
        await opened.press("r" if task != "restore" else "b")
        await opened.until(lambda: opened.open_task in NAMES and opened.sees("esc home"), "a task")
        await opened.click(name)
        await is_open(opened, task)
        assert f"› {name}" in " ".join(opened.text.split())


def tasks_shown(opened: Desk) -> tuple[OpenDesk, list[str]]:
    """The opened backup, and a list that gets each task it goes to from now on."""
    screen = opened.app.screen
    assert isinstance(screen, OpenDesk)
    shown: list[str] = []

    def note(task: str) -> None:
        shown.append(task)

    screen.watch(screen, "tab", note, init=False)
    return screen, shown


@on_the_desk
async def test_two_changes_of_the_task_at_once_end_on_the_last_one() -> None:
    async with desk() as opened:
        await opened.press("r")
        await is_open(opened, "restore")
        screen, shown = tasks_shown(opened)
        screen.tab = "add_files"
        screen.tab = "rebuild"
        await opened.settle()
        assert shown == ["add_files", "rebuild"]
        assert "› Rebuild" in " ".join(opened.text.split())


@on_the_desk
async def test_two_clicks_on_tabs_at_once_end_on_the_last_one() -> None:
    async with desk() as opened:
        await opened.press("r")
        await is_open(opened, "restore")
        _, shown = tasks_shown(opened)
        await opened.click_at_once("Add files", "Rebuild")
        await opened.until(lambda: opened.open_task == "rebuild", "Rebuild")
        await opened.settle()
        assert shown in (["rebuild"], ["add_files", "rebuild"])
        assert "› Rebuild" in " ".join(opened.text.split())


@on_the_desk
async def test_what_was_entered_is_still_there_after_a_visit_to_home(tmp_path: Path) -> None:
    async with desk() as opened:
        await opened.press("r")
        await is_open(opened, "restore")
        backup = opened.app.opened_backup
        opened.tasks.restore.source_paths = [tmp_path]
        await opened.press("escape")
        await opened.until(lambda: opened.sees(CLAIM, "an opened backup"), "Home")
        await opened.press("r")
        await is_open(opened, "restore")
        assert opened.tasks.restore.source_paths == [tmp_path]
        assert opened.app.opened_backup is backup
