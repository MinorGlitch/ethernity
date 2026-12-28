"""What the app does for any task screen. The screen here belongs to the test."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from textual.app import ComposeResult
from textual.widgets import Static

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.dialogs import Masthead, TaskScreen
from ethernity.app.desk.run_screen import RunJob
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.render.errors import RenderValidationError
from ethernity.tasks.endings import StoryAct, StoryButton
from ethernity.tasks.page_plan import documents_to_make
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.saved_defaults import load_saved_settings
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import Desk, desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records
from tests.support.desk_run import HeldRun, OtherStories, backup_job, held_backup

CLAIM = "backups that live on paper"
MINE = "The choices of this task"


class Choices(TaskScreen):
    """A task screen with one widget, which asks the app for everything."""

    def __init__(self, opened: Desk) -> None:
        super().__init__(opened.app.task_states)
        self.words = Static(MINE)
        self.came_back: list[tuple[RunEnding, StoryAct | None]] = []

    def compose(self) -> ComposeResult:
        yield Masthead("Choices")
        yield self.words

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        self.came_back.append((ending, act))
        super().go_on_after(ending, act)


@asynccontextmanager
async def choices(records: Path) -> AsyncIterator[tuple[Desk, Choices, HeldRun, RunJob]]:
    """The test's own task over Home, and a job for it whose run waits for the test."""
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    tasks = TaskModels.fresh(settings)
    tasks.backup = state = held_backup(records)
    state.run.prepare(documents_to_make(state).documents)
    async with desk(tasks=tasks) as opened:
        screen = Choices(opened)
        await opened.show(screen)
        try:
            yield opened, screen, state.run, backup_job(state)
        finally:
            state.run.release()


async def look(opened: Desk) -> None:
    await opened.until(lambda: opened.sees("Create this backup?", "enter go"), "the last look")


@on_the_desk
async def test_a_job_opens_one_last_look_and_esc_leads_back(tmp_path: Path) -> None:
    async with choices(some_records(tmp_path)) as (opened, screen, _run, job):
        screen.words.post_message(TaskScreen.RunAsked(job))
        screen.words.post_message(TaskScreen.RunAsked(job))
        await look(opened)
        await opened.press("escape")
        await opened.until(lambda: opened.sees(MINE), "the task")
        # Nothing ran, so there is nothing to go on from.
        assert screen.came_back == []


@on_the_desk
async def test_after_a_good_run_the_task_is_empty_and_esc_goes_home(tmp_path: Path) -> None:
    async with choices(some_records(tmp_path)) as (opened, screen, run, job):
        screen.post_message(TaskScreen.RunAsked(job))
        await look(opened)
        run.release()
        await opened.create()
        await opened.until(lambda: opened.sees("Your backup is ready", "enter go"), "the result")
        await opened.press("escape")
        await opened.until(lambda: opened.sees(CLAIM, "Turn files into pages"), "Home")
        [(ending, act)] = screen.came_back
        assert (ending.result, act) == (opened.result, None)
        assert opened.tasks.backup.marked == ()


@on_the_desk
async def test_the_way_back_from_a_failure_reaches_the_task_with_its_name(tmp_path: Path) -> None:
    async with choices(some_records(tmp_path)) as (opened, screen, run, job):
        screen.post_message(TaskScreen.RunAsked(job))
        await look(opened)
        await opened.create()
        await asyncio.to_thread(run.wait_before, "drawn 1")
        run.error = RenderValidationError("Page 3: the code can't be read back")
        run.release()
        await opened.until(lambda: opened.sees("Use larger codes", "enter go"), "the failure")
        await opened.click("Use larger codes")
        await opened.until(lambda: opened.sees(MINE), "the task")
        assert [act for _ending, act in screen.came_back] == ["larger_codes"]
        assert len(opened.tasks.backup.marked) == 1


@pytest.mark.parametrize("act", ["only_sheets", None])
@on_the_desk
async def test_a_task_that_saved_is_over_also_when_it_names_a_way_on(
    tmp_path: Path, act: str | None
) -> None:
    buttons = (StoryButton("open_pdfs", "Open the PDFs"), StoryButton("only_sheets", "Only shards"))
    async with choices(some_records(tmp_path)) as (opened, screen, run, job):
        assert isinstance(job.stories, OtherStories)
        stories = replace(job.stories, ends={"buttons": buttons})
        screen.post_message(
            TaskScreen.RunAsked(replace(job, stories=stories, here="backup 8d44f129"))
        )
        await look(opened)
        assert opened.text.splitlines()[0].split()[-3:] == ["›", "backup", "8d44f129"]
        run.release()
        await opened.create()
        await opened.until(lambda: opened.sees("Only shards", "enter go", "esc home"), "the result")
        # What was saved must not be ready to be saved a second time.
        assert opened.tasks.backup.marked == ()
        await (opened.press("escape") if act is None else opened.click("Only shards"))
        await opened.until(lambda: opened.sees(MINE if act else CLAIM), "what comes next")
        # The words of the task are in view before its screen is told of the end.
        await opened.until(lambda: len(screen.came_back) == 1, "the end to come back")
        [(ending, taken)] = screen.came_back
        assert (ending.result, taken) == (opened.result, act)


@on_the_desk
async def test_a_job_is_not_taken_from_a_task_that_was_left(tmp_path: Path) -> None:
    async with choices(some_records(tmp_path)) as (opened, screen, _run, job):
        screen.dismiss()
        await opened.until(lambda: opened.sees(CLAIM), "Home")
        opened.app.post_message(TaskScreen.RunAsked(job))
        await opened.settle()
        assert opened.sees(CLAIM)


def changed_settings(opened: Desk) -> SettingsTaskState:
    settings = opened.tasks.settings.model_copy(deep=True)
    settings.set_setting_value("backup_shard_threshold", 3)
    settings.set_setting_value("backup_shard_count", 5)
    settings.save_pending = False
    return settings


@on_the_desk
async def test_changed_settings_hold_for_every_task_at_once() -> None:
    async with desk() as opened:
        screen = Choices(opened)
        await opened.show(screen)
        screen.words.post_message(TaskScreen.SettingsChanged(changed_settings(opened)))
        await opened.until(lambda: opened.tasks.backup.shard_count == 5, "the new settings")
        screen.dismiss()
        await opened.until(lambda: opened.sees("any 3 of 5 shards"), "Home with them")


@on_the_desk
async def test_settings_that_are_saved_after_the_way_home_change_home_too() -> None:
    async with desk() as opened:
        await opened.until(lambda: opened.sees("any 2 of 3 shards"), "Home")
        opened.app.post_message(TaskScreen.SettingsChanged(changed_settings(opened)))
        await opened.until(lambda: opened.sees("any 3 of 5 shards"), "the new settings")
