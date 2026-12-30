"""Quitting: it asks only when something would be lost, and Stay is selected."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from itertools import product
from pathlib import Path

import pytest

from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.dialogs import Confirm, PassphraseDialog
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from tests.support.desk import Desk, desk
from tests.support.samples import in_windows

SECRET = "correct horse battery staple"
QUESTION = "Quit and lose this?"
QUIT_KEYS = ["q", "ctrl+c", "ctrl+q"]


def _held() -> TaskModels:
    tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
    tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(8)]
    tasks.add_files.passphrase = SECRET
    return tasks


async def _asked(opened: Desk, *words: str) -> None:
    """Wait for the question, and for the words that it is to show with it.

    The question is drawn first and the rest a moment later, so words that are only
    looked for once are missed where the desk is slow.
    """
    await opened.until(lambda: opened.sees(QUESTION, *words), f"the question with {words}")


async def _gone(opened: Desk) -> None:
    await opened.until(lambda: not opened.sees(QUESTION), "the question to go")
    assert not opened.closed


@pytest.mark.parametrize("key", QUIT_KEYS)
def test_with_nothing_to_lose_it_quits_at_once(key: str) -> None:
    async def run() -> None:
        async with desk() as opened:
            await opened.until(lambda: opened.sees("q quit"), "how to quit")
            await opened.press(key)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def test_saved_settings_alone_are_nothing_to_lose() -> None:
    saved = load_saved_settings(DEFAULT_CONFIG_PATH)
    saved.set_setting_value("backup_shard_count", 5)
    saved.save_pending = False

    async def run() -> None:
        async with desk(tasks=TaskModels.fresh(saved)) as opened:
            await opened.quit()

    asyncio.run(run())


@pytest.mark.parametrize("key", QUIT_KEYS)
def test_it_asks_names_what_would_be_lost_and_stay_is_selected(key: str) -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press(key)
            await _asked(opened, "New backup", "8 marked files", "Add files", "a typed passphrase")
            await _asked(opened, "←→ choose   enter go   esc stay")
            assert not opened.sees("correct")
            await opened.press("enter")
            await _gone(opened)
            assert len(opened.tasks.backup.input_paths) == 8

    asyncio.run(run())


@pytest.mark.parametrize("small", [False, True])
def test_it_asks_about_a_passphrase_that_is_being_typed(small: bool) -> None:
    answers: list[str | None] = []

    async def run() -> None:
        async with desk() as opened:
            dialog = PassphraseDialog("Your own passphrase", "Nobody can reset it.", twice=False)
            await opened.show(dialog, answers.append)
            await opened.type(SECRET)
            if small:
                await opened.resize(80, 24)
            await opened.press("ctrl+c" if small else "ctrl+q")
            await _asked(opened, "Just typed", "a passphrase")
            assert not opened.sees("correct")
            await opened.press("enter")
            await _gone(opened)
            if small:
                await opened.resize(120, 36)
            await opened.press("enter")
            await opened.until(lambda: answers == [SECRET], "the passphrase")
            # The dialog has passed it on, and nothing else holds it here.
            await opened.quit()

    asyncio.run(run())


def test_over_home_a_dialog_tells_its_own_keys_and_then_home_does_again() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.until(lambda: opened.sees("q quit"), "the keys of Home")
            before = opened.text.splitlines()[-1]
            await opened.press("q")
            await _asked(opened, "enter go", "esc stay")
            await opened.settle()
            assert not opened.sees("enter open")
            assert not opened.sees("q quit")
            await opened.press("escape")
            await opened.until(
                lambda: opened.text.splitlines()[-1] == before, "the same keys again"
            )

    asyncio.run(run())


def test_the_question_names_unsaved_settings() -> None:
    tasks = TaskModels.fresh(load_saved_settings(DEFAULT_CONFIG_PATH))
    tasks.settings.set_setting_value("backup_shard_count", 5)
    tasks.settings.save_pending = True

    async def run() -> None:
        async with desk(tasks=tasks) as opened:
            await opened.press("q")
            await _asked(opened, "Settings", "unsaved settings")

    asyncio.run(run())


def test_a_second_key_neither_quits_nor_asks_twice() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            for first, second in product(QUIT_KEYS, repeat=2):
                await opened.press(first)
                await _asked(opened)
                await opened.press(second)
                assert opened.sees(QUESTION), (first, second)
                assert not opened.closed, (first, second)
                await opened.press("escape")
                await _gone(opened)

    asyncio.run(run())


@pytest.mark.parametrize(
    "keys", [["right", "enter"], ["tab", "enter"], ["right", "right", "enter"]]
)
def test_quit_is_one_step_to_the_right(keys: list[str]) -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press("q")
            await _asked(opened)
            await opened.press(*keys)
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def test_the_way_back_to_stay_is_the_left_arrow() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press("q")
            await _asked(opened)
            await opened.press("right", "left", "left", "enter")
            await _gone(opened)

    asyncio.run(run())


def test_the_answers_can_be_clicked() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press("q")
            await _asked(opened)
            await opened.click("Stay")
            await _gone(opened)
            await opened.press("q")
            await _asked(opened)
            await opened.click("Quit")
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def test_quit_among_the_commands_asks_too() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press("ctrl+p")
            await opened.until(lambda: opened.sees("Close Ethernity"), "the commands")
            await opened.type("quit")
            await opened.press("enter")
            await _asked(opened)

    asyncio.run(run())


def test_in_a_window_that_is_too_small_it_still_asks_and_quits() -> None:
    async def run() -> None:
        async with desk(tasks=_held(), size=(90, 26)) as opened:
            await opened.until(lambda: opened.sees("Make the window larger"), "the message")
            await opened.press("ctrl+c")
            await _asked(opened, "8 marked files", "Stay")
            assert not opened.sees("Make the window larger")
            await opened.press("escape")
            await opened.until(lambda: opened.sees("Make the window larger"), "the message")
            await opened.press("ctrl+c")
            await _asked(opened)
            await opened.press("right", "enter")
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def _answers_in_view(opened: Desk) -> bool:
    return re.search(r"Stay +Quit", opened.text) is not None


@in_windows((20, 6), (20, 10), (40, 10), (60, 8), (80, 24), (116, 12))
def test_in_a_tiny_window_the_question_the_losses_and_quit_are_in_view(
    size: tuple[int, int],
) -> None:
    async def run() -> None:
        async with desk(tasks=_held(), size=size) as opened:
            await opened.press("ctrl+c")
            await _asked(opened, "New backup", "8 marked files", "Add files", "a typed passphrase")
            await opened.until(lambda: _answers_in_view(opened), "both answers")
            await opened.press("right", "enter")
            await opened.until(lambda: opened.closed, "the desk to close")

    asyncio.run(run())


def _everything_held() -> TaskModels:
    tasks = _held()
    for state in (tasks.restore, tasks.replace_recovery_docs, tasks.rebuild):
        state.source_paths = [Path("/backup")]
    tasks.kit.paper_size = "LETTER"
    tasks.settings.save_pending = True
    return tasks


@in_windows((20, 4), (20, 6), (40, 10), (80, 24), (90, 26))
def test_what_does_not_fit_can_be_scrolled_between_the_question_and_the_answers(
    size: tuple[int, int],
) -> None:
    async def run() -> None:
        async with desk(tasks=_everything_held(), size=size) as opened:
            await opened.press("ctrl+c")
            await _asked(opened, "New backup", "8 marked files")
            await opened.until(lambda: _answers_in_view(opened), "both answers")
            for _ in range(20):
                await opened.press("down")
            await opened.until(lambda: opened.sees("unsaved settings"), "the last loss")
            assert opened.sees(QUESTION)
            assert _answers_in_view(opened)
            await opened.press("enter")
            await _gone(opened)

    asyncio.run(run())


def test_the_question_stays_when_the_window_shrinks_and_grows() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            await opened.press("q")
            await _asked(opened)
            await opened.shrink(80, 24)
            assert opened.sees(QUESTION, "Stay")
            await opened.resize(120, 36)
            assert opened.sees(QUESTION, "Stay")
            await opened.press("escape")
            await opened.until(lambda: opened.sees("pages of codes"), "Home")

    asyncio.run(run())


def test_while_files_are_written_it_says_so_and_does_not_ask() -> None:
    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            assert opened.app.begin_run() is not None
            await opened.press("q")
            await opened.until(lambda: opened.sees("Files are being written"), "the reason")
            assert not opened.sees(QUESTION)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("keys", "answer"), [(["enter"], False), (["escape"], False), (["right", "enter"], True)]
)
def test_any_question_answers_yes_only_when_yes_is_chosen(keys: list[str], answer: bool) -> None:
    answers: list[bool | None] = []
    keep: Callable[[bool | None], None] = answers.append

    async def run() -> None:
        async with desk() as opened:
            question = Confirm("Leave [this] out?", "It is not saved.", yes="Leave out", no="Keep")
            await opened.show(question, keep)
            assert opened.sees("Leave [this] out?", "It is not saved.", "Keep", "Leave out")
            await opened.press(*keys)
            await opened.until(lambda: answers == [answer], "the answer")

    asyncio.run(run())


@pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q"])
def test_from_a_dialog_the_quit_keys_ask_too(key: str) -> None:
    answers: list[bool | None] = []
    keep: Callable[[bool | None], None] = answers.append

    async def run() -> None:
        async with desk(tasks=_held()) as opened:
            question = Confirm("Leave it out?", "It is not saved.", yes="Leave out", no="Keep")
            await opened.show(question, keep)
            await opened.press(key)
            await _asked(opened)
            await opened.press("escape")
            await _gone(opened)
            # The dialog below is still there, and was not answered.
            assert opened.sees("Leave it out?")
            assert not answers

    asyncio.run(run())
