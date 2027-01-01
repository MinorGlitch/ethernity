"""Home: opening a task, what it says about the saved settings, and what the tasks still hold."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from textual import events

from ethernity.app.desk import home
from ethernity.app.desk.defaults import load_saved_settings
from ethernity.app.desk.pictures.logo import Logo
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit import service as kit_service
from tests.support.desk import Desk, desk
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.screens import quick_kit_count

SECRET = "correct horse battery staple"

KEYS = {
    "n": "New backup",
    "r": "Restore",
    "a": "Add files",
    "s": "Replace shards",
    "b": "Rebuild",
    "k": "Recovery kit",
    "comma": "Settings",
    "question_mark": "Help",
}


def _settings(**changes: object) -> SettingsTaskState:
    settings = load_saved_settings(DEFAULT_CONFIG_PATH)
    for key, value in changes.items():
        settings.set_setting_value(key, value)
    settings.save_pending = False
    return settings


async def _is_open(opened: Desk, name: str) -> None:
    def is_open() -> bool:
        task = opened.open_task
        on_top = "Help" if opened.shows_help else home.TASK_NAMES.get(task) if task else None
        return on_top == name and opened.sees("esc home")

    await opened.until(is_open, f"{name} to open")


async def _is_home(opened: Desk) -> None:
    await opened.until(lambda: opened.sees("backups that live on paper", "pages of codes"), "Home")


@pytest.fixture
def quick_kit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make up the pages of a kit. To count them it is laid out, which takes a while."""
    monkeypatch.setattr(kit_service, "count_kit", quick_kit_count)


# Opening a task


@pytest.mark.usefixtures("quick_kit")
async def test_the_shortcuts_open_each_task_and_esc_returns_home() -> None:
    async with desk() as opened:
        for key, name in KEYS.items():
            await opened.press(key)
            await _is_open(opened, name)
            await opened.press("escape")
            await _is_home(opened)


async def test_the_separator_ignores_clicks_but_the_task_description_opens_its_task() -> None:
    async with desk() as opened:
        await _is_home(opened)
        await opened.click("or open a backup you have")
        assert opened.open_task is None
        await opened.click("When one is lost")
        await _is_open(opened, "Replace shards")


@pytest.mark.parametrize("keys", [("enter", "enter"), ("n", "r")])
async def test_keys_in_quick_succession_open_one_screen(keys: tuple[str, str]) -> None:
    async with desk() as opened:
        await opened.press_at_once(*keys)
        await _is_open(opened, "New backup")
        await opened.press("escape")
        await _is_home(opened)


@pytest.mark.usefixtures("quick_kit")
async def test_selection_stops_at_each_end_and_enter_opens_the_selected_task() -> None:
    async with desk() as opened:
        await opened.press("up")
        await _is_home(opened)
        for words in (
            "Scan the pages",
            "A few new pages",
            "New shards",
            "The original and its updates",
            "A web page",
        ):
            await opened.press("down")
            await opened.until(lambda words=words: opened.sees(words), words)
        await opened.press("down", "enter")
        await _is_open(opened, "Recovery kit")


@pytest.mark.parametrize(
    ("size", "needed", "sheets", "words"),
    [
        (LARGE_WINDOW, 3, 5, "The pages plus any 3 of 5 shards open it."),
        (LARGE_WINDOW, 5, 5, "The pages plus all 5 shards open it."),
        (USUAL_WINDOW, 1, 1, "The pages plus the shard open it."),
    ],
)
async def test_home_explains_the_saved_quorum(
    size: tuple[int, int], needed: int, sheets: int, words: str
) -> None:
    saved = _settings(backup_shard_threshold=needed, backup_shard_count=sheets)

    async with desk(tasks=TaskModels.fresh(saved), size=size) as opened:
        await opened.until(lambda: opened.sees(words, "SHARD 1"), "the sentence and a shard")
        # Restore cannot assume that the backup being opened uses today's settings.
        await opened.press("down")
        await opened.until(lambda: opened.sees("enough shards.", "SHARD"), "the papers")
        assert not re.search(r"SHARD \d", opened.text)


async def test_a_backup_without_sheets_shows_none(monkeypatch: pytest.MonkeyPatch) -> None:
    # The settings can't say this today, but a backup can.
    alone = BackupRequest(recovery_method="single_phrase")
    monkeypatch.setattr(home, "request_from_saved_defaults", lambda *_: alone)

    async with desk() as opened:
        await opened.until(
            lambda: opened.sees("The pages and the guide open it.", "RECOVERY"), "the sentence"
        )
        assert not opened.sees("SHARD")


async def test_changed_defaults_reach_home_and_the_next_backup() -> None:
    async with desk() as opened:
        await opened.until(lambda: opened.sees("any 2 of 3 shards"), "Home")
        opened.app.take_settings(_settings(backup_shard_threshold=3, backup_shard_count=5))
        await opened.until(lambda: opened.sees("any 3 of 5 shards"), "the new settings")
        await opened.open_new_backup()
        await opened.until(lambda: opened.sees("any 3 of 5 shards"), "the changed quorum")


async def test_a_task_that_holds_something_says_so_and_nothing_secret() -> None:
    async with desk() as opened:
        await opened.press("n")
        await _is_open(opened, "New backup")
        opened.tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(8)]
        opened.tasks.add_files.inputs.passphrase = SECRET
        await opened.press("escape")
        await opened.until(
            lambda: opened.sees("8 marked files", "a typed passphrase"), "what the tasks hold"
        )
        assert not opened.sees("Turn files into pages")
        assert not opened.sees("Print an update")
        assert opened.sees("Get the files back", "Fold updates into one")
        assert not opened.sees("correct")
        assert "28" not in opened.text
        await opened.press("r")
        await _is_open(opened, "Restore")
        opened.tasks.backup.input_paths = []
        await opened.press("escape")
        await opened.until(lambda: opened.sees("Turn files into pages"), "the usual words")


async def test_what_a_task_holds_is_never_cut() -> None:
    """The room for it is the same in every window, so the smallest one shows it."""
    tasks = TaskModels.fresh(_settings())
    for state in (tasks.add_files, tasks.replace_recovery_docs, tasks.rebuild, tasks.restore):
        state.inputs.passphrase = SECRET
    tasks.backup.input_dirs = [Path(f"/records/{n}") for n in range(1000)]
    tasks.backup.input_paths = [Path(f"/records/{n}.pdf") for n in range(1000)]
    tasks.backup.passphrase = SECRET
    tasks.add_files.inputs.source_paths = [Path("/backup")]
    tasks.add_files.input_paths = [Path("/records/will.pdf")]
    tasks.replace_recovery_docs.inputs.recovery_documents = [Path("/sheet.pdf")]
    tasks.rebuild.inputs.source_paths = [Path("/backup")]
    tasks.kit.paper_size = "LETTER"

    async with desk(tasks=tasks, size=SMALLEST_WINDOW) as opened:
        await _is_home(opened)
        assert opened.sees(
            "1000 marked folders",
            "a typed passphrase",
            "an opened backup",
            "loaded shards",
            "changed choices",
        )
        assert "\N{HORIZONTAL ELLIPSIS}" not in opened.text
        await opened.press("q")
        await opened.until(
            lambda: opened.sees(
                "1000 marked folders, 1000 marked files, a typed",
                "an opened backup, 1 new file, a typed passphrase",
            ),
            "everything in the question",
        )


# A bad start


@pytest.mark.parametrize("content", ["this is [not toml", "[defaults.backup]\nshard_count = 'x'\n"])
async def test_home_starts_with_a_broken_settings_file_and_says_so(
    tmp_path: Path, content: str
) -> None:
    broken = tmp_path / "config.toml"
    broken.write_text(content, encoding="utf-8")

    async with desk(settings_file=broken) as opened:
        await _is_home(opened)
        assert opened.tasks.settings.config_path == broken
        await opened.until(
            lambda: opened.sees("settings file can't be used"), "word of the broken file"
        )
        await opened.press("n")
        await _is_open(opened, "New backup")


async def test_the_logo_moves_on_home_and_stands_still_under_another_screen() -> None:
    async with desk() as opened:
        logo = opened.app.screen.query_one(Logo)
        await opened.until(lambda: logo.frame is not None, "the logo to move")
        await opened.press("comma")
        await _is_open(opened, "Settings")
        assert not logo.moves
        assert logo.frame is None
        await opened.press("escape")
        await _is_home(opened)
        await opened.until(lambda: logo.frame is not None, "the logo to move again")


async def test_the_logo_stands_still_while_the_terminal_has_no_focus() -> None:
    async with desk() as opened:
        app = opened.app
        logo = app.screen.query_one(Logo)
        await opened.until(lambda: logo.frame is not None, "the logo to move")
        app.post_message(events.AppBlur())
        await opened.until(
            lambda: not app.app_focus and logo.frame is None, "the logo to stand still"
        )
        app.post_message(events.AppFocus())
        await opened.until(lambda: logo.frame is not None, "the logo to move again")
