"""New backup from Home to its result and back, on the screens as the app joins them."""

from __future__ import annotations

import asyncio
import errno
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, chdir
from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.printing.page_plan import documents_to_make
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.dialogs import QuitDialog, TaskScreen
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.render.errors import RenderValidationError
from tests.support.desk import Desk, desk, some_records
from tests.support.runs import HeldRun, backup_job
from tests.support.samples import USUAL_WINDOW
from tests.support.screens import made_up_backup_count

FILES = "notes.txt"
CLAIM = "backups that live on paper"
QUESTION = "Quit and lose this?"


@asynccontextmanager
async def desk_in(records: Path, tasks: TaskModels | None = None) -> AsyncIterator[Desk]:
    """Start the desk in a folder, as the user does."""
    with chdir(records):
        async with desk(tasks=tasks) as opened:
            yield opened


@asynccontextmanager
async def desk_with_a_backup(records: Path) -> AsyncIterator[tuple[Desk, HeldRun]]:
    """The desk with one marked file. Its run waits for the test. The settings are 3 of 5 sheets."""
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_shard_threshold", 3)
    settings.set_setting_value("backup_shard_count", 5)
    settings.save_pending = False
    tasks = TaskModels.fresh(settings)
    output = records.parent / "paper"
    output.mkdir()
    tasks.backup.input_paths = [records / FILES]
    tasks.backup.output_dir = output
    run = HeldRun()
    run.prepare(documents_to_make(tasks.backup).documents)
    with (
        run.held_job(),
        patch(
            "ethernity.app.desk.screens.backup.count_backup",
            side_effect=lambda state, **_: made_up_backup_count(state),
        ),
    ):
        async with desk_in(records, tasks) as opened:
            try:
                yield opened, run
            finally:
                run.release()


async def finish(opened: Desk, run: HeldRun) -> None:
    await opened.open_new_backup()
    await opened.review()
    run.release()
    await opened.create()
    await opened.until(lambda: opened.sees("Your backup is ready", "enter go"), "the result")


async def is_home(opened: Desk) -> None:
    await opened.until(lambda: opened.sees(CLAIM), "Home")


async def test_esc_goes_back_one_screen_at_a_time_and_keeps_every_choice(tmp_path: Path) -> None:
    async with desk_in(some_records(tmp_path)) as opened:
        await is_home(opened)
        await opened.click("New backup")
        await opened.until(lambda: opened.sees(FILES, "Mark something"), "the files")
        await opened.mark(FILES)
        chosen = opened.tasks.backup.model_copy(deep=True)
        await opened.review()
        await opened.press("escape")
        await opened.until(lambda: opened.sees(FILES, "1 file,"), "the choices")
        await opened.press("escape")
        await opened.until(lambda: opened.sees(CLAIM, "1 marked file"), "Home")
        assert opened.tasks.backup == chosen


@pytest.mark.parametrize("dialog", ["More options", "Save the backup in", QUESTION])
async def test_under_a_dialog_only_its_own_keys_are_told(tmp_path: Path, dialog: str) -> None:
    key = {"More options": "m", "Save the backup in": "w", QUESTION: "ctrl+q"}[dialog]
    async with desk_in(some_records(tmp_path)) as opened:
        await opened.open_new_backup()
        await opened.mark(FILES)
        await opened.until(lambda: opened.sees("space mark", "esc home"), "the keys")
        before = opened.text.splitlines()[-1]
        await opened.press(key)
        await opened.until(
            lambda: opened.sees(dialog, "enter ") and opened.text.count(" esc ") == 1,
            f"the keys for {dialog}",
        )
        assert not opened.sees("space mark")
        assert not opened.sees("esc home")
        await opened.press("escape")
        await opened.until(lambda: opened.text.splitlines()[-1] == before, "the same keys again")


@pytest.mark.portability
async def test_quitting_does_not_wait_for_the_last_look_to_be_ready(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        run.look.clear()
        await opened.open_new_backup()
        await opened.press("r")
        await opened.until(lambda: opened.sees("Create this backup?"), "the last look")
        await opened.press("ctrl+q")
        await opened.until(lambda: opened.sees(QUESTION, "1 marked file"), "the question")
        await opened.press("right", "enter")
        await opened.until(lambda: opened.closed, "the desk to close")
    assert run.states == []


async def test_esc_on_a_result_goes_home_and_the_next_backup_starts_empty(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    async with desk_with_a_backup(records) as (opened, run):
        opened.tasks.backup.output_dir = records
        await finish(opened, run)
        await opened.press("escape")
        await opened.until(lambda: opened.sees(CLAIM, "Turn files into pages"), "Home")
        assert opened.tasks.backup.marked == ()
        await opened.open_new_backup()
        # With the saved settings, and with the folder that was just made.
        await opened.until(
            lambda: opened.sees("Mark something", "any 3 of 5", "backup-0123456789abcdef"),
            "an empty backup",
        )


@pytest.mark.portability
async def test_a_finished_backup_is_nothing_to_lose(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await finish(opened, run)
        await opened.quit()


@pytest.mark.portability
async def test_a_stopped_backup_leads_back_to_its_files(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        await opened.create()
        await opened.press("escape")
        run.release()
        await opened.until(lambda: opened.sees("Stopped", "enter go"), "the stop")
        await opened.press("enter")
        await opened.until(lambda: opened.sees(FILES, "1 file,"), "the choices")
        assert opened.result is None


@pytest.mark.parametrize(
    ("before", "error", "button", "place"),
    [
        (
            "begin 2",
            lambda: OSError(errno.ENOSPC, "No space left on device"),
            "Choose another folder",
            "Save the backup in",
        ),
        (
            "drawn 1",
            lambda: RenderValidationError("Page 3: the code can't be read back"),
            "Use larger codes",
            "More options",
        ),
    ],
)
async def test_a_failure_leads_to_the_choice_that_its_button_names(
    tmp_path: Path, before: str, error: Callable[[], Exception], button: str, place: str
) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        await opened.create()
        await asyncio.to_thread(run.wait_before, before)
        run.error = error()
        run.release()
        await opened.until(lambda: opened.sees(button, "enter go"), "the failure")
        await opened.click(button)
        await opened.until(lambda: opened.sees(place, "esc close"), place)
        await opened.press("escape")
        await opened.until(lambda: opened.sees(FILES, "1 file,"), "the choices")


async def test_help_opens_over_a_task_and_esc_comes_back(tmp_path: Path) -> None:
    async with desk_in(some_records(tmp_path)) as opened:
        await opened.open_new_backup()
        await opened.mark(FILES)
        for words in (FILES, "Create this backup?"):
            await opened.press_at_once("question_mark", "question_mark")
            await opened.until(lambda: opened.shows_help and opened.sees("esc back"), "the help")
            await opened.press("escape")
            await opened.until(lambda words=words: opened.sees(words), "the task")
            if words == FILES:
                await opened.review()


async def test_a_review_that_was_left_at_once_opens_nothing_later(tmp_path: Path) -> None:
    async with desk_in(some_records(tmp_path)) as opened:
        await opened.open_new_backup()
        await opened.mark(FILES)
        screen = opened.app.screen
        assert isinstance(screen, TaskScreen)
        request = TaskScreen.RunAsked(screen, backup_job(opened.tasks.backup))
        await opened.press_at_once("r", "escape")
        await is_home(opened)
        # Even a completed request arriving after escape must not reopen the review.
        opened.app.post_message(request)
        await opened.settle()
        assert opened.sees(CLAIM)
        await opened.open_new_backup()
        await opened.until(
            lambda: opened.sees(FILES, "1 file,"), "the file kept after leaving review"
        )


async def test_a_run_goes_on_in_a_window_that_is_too_small(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        await opened.create()
        await opened.resize(100, 30)
        run.release()
        await opened.until(lambda: not opened.app.busy, "the end of the run")
        await opened.resize(*USUAL_WINDOW)
        await opened.until(lambda: opened.sees("Your backup is ready"), "the result")


# Quitting while a run starts


@pytest.mark.portability
async def test_a_press_that_arrives_under_the_question_starts_nothing(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        await opened.ask_to_quit_while_the_button_acts("ctrl+q")
        await opened.until(lambda: opened.sees(QUESTION), "the question")
        assert not opened.app.busy
        await opened.press("right", "enter")
        await opened.until(lambda: opened.closed, "the desk to close")
        assert run.states == []
        assert opened.result is None


@pytest.mark.portability
async def test_after_stay_the_run_can_be_started(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, _run):
        await opened.open_new_backup()
        await opened.review()
        await opened.ask_to_quit_while_the_button_acts("ctrl+c")
        await opened.press("escape")
        await opened.until(lambda: opened.sees("Create this backup?", "enter go"), "the last look")
        await opened.create()
        assert opened.app.busy


@pytest.mark.portability
async def test_a_press_that_arrives_while_the_desk_closes_starts_nothing(tmp_path: Path) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        # With nothing to lose there is no question, as for a recovery kit.
        opened.tasks.reset("backup")
        await opened.ask_to_quit_while_the_button_acts("ctrl+c")
        await opened.until(lambda: opened.closed, "the desk to close")
        assert run.states == []


@pytest.mark.parametrize(
    "first,second", [("q", "enter"), ("ctrl+c", "enter"), ("enter", "q"), ("enter", "ctrl+q")]
)
@pytest.mark.portability
async def test_enter_and_a_key_that_quits_never_give_a_run_and_the_question(
    tmp_path: Path, first: str, second: str
) -> None:
    async with desk_with_a_backup(some_records(tmp_path)) as (opened, run):
        await opened.open_new_backup()
        await opened.review()
        # Enter can choose Stay before the next paint. Require evidence that the
        # question actually opened before accepting the review we started on.
        screens: list[object] = []
        opened.app.screen_change_signal.subscribe(opened.app, screens.append, immediate=True)
        await opened.press_at_once(first, second)
        await opened.until(
            lambda: opened.app.busy or any(isinstance(s, QuitDialog) for s in screens),
            "a run or a quit question",
        )
        assert not opened.closed
        if opened.app.busy:
            assert not any(isinstance(s, QuitDialog) for s in screens)
            assert not opened.sees(QUESTION)
            await opened.press("ctrl+c")
            await opened.until(lambda: opened.sees("Files are being written"), "the reason")
            assert not opened.closed
        else:
            await opened.until(
                lambda: opened.sees(QUESTION) or opened.sees("Create this backup?", "enter go"),
                "the quit question or the review after Stay",
            )
            assert not opened.app.busy
            assert run.states == []
