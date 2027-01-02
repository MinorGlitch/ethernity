"""Every task opens from Home into its own screen, and leads back there."""

from __future__ import annotations

import pytest

from tests.support.desk import Desk, desk

NAMES = {
    "restore": "Restore",
    "add_files": "Add files",
    "replace_recovery_docs": "Replace shards",
    "rebuild": "Rebuild",
}


async def is_open(opened: Desk, task: str) -> None:
    await opened.until(
        lambda: (
            opened.open_task == task
            and opened.sees("esc home")
            and (task not in NAMES or f"› {NAMES[task]}" in " ".join(opened.text.split()))
        ),
        task,
    )


# The four opened-backup tabs share one screen and Help binding.
@pytest.mark.parametrize(("key", "task"), [("b", "rebuild"), ("k", "kit"), ("comma", "settings")])
async def test_help_returns_to_the_task_that_opened_it(key: str, task: str) -> None:
    async with desk() as opened:
        await opened.press(key)
        await is_open(opened, task)
        await opened.press_at_once("question_mark", "question_mark")
        await opened.until(lambda: opened.shows_help and opened.sees("esc back"), "the help")
        await opened.press("escape")
        await is_open(opened, task)


async def test_clicking_tabs_switches_between_tasks_on_the_same_backup() -> None:
    async with desk() as opened:
        await opened.press("b")
        await is_open(opened, "rebuild")
        for task, name in NAMES.items():
            await opened.click(name)
            await is_open(opened, task)


async def test_two_clicks_on_tabs_at_once_end_on_the_last_one() -> None:
    async with desk() as opened:
        await opened.press("r")
        await is_open(opened, "restore")
        await opened.click_at_once("Add files", "Rebuild")
        await is_open(opened, "rebuild")
