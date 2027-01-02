"""Help: the keys of the screen it opened from, and what to do when something is wrong."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.task_types import TaskModels
from tests.support.desk import Desk, desk
from tests.support.new_place_tasks import open_restore
from tests.support.opened_backup import with_versions
from tests.support.samples import LARGE_WINDOW, MANY_FILES, SMALLEST_WINDOW

TROUBLES = (
    "A page won't scan",
    "A shard is lost",
    "The passphrase is lost",
    "Someone has a shard",
    "Which updates to keep",
)
ALWAYS = {"ctrl+p": "commands", "ctrl+c": "quit"}
# Two versions, so that an opened backup has the key for the changes too.
VERSIONS = with_versions(MANY_FILES, MANY_FILES | {"will-2026.pdf": 5_000})


def in_the_line(opened: Desk) -> dict[str, str]:
    """What the line of keys at the bottom says each key does."""
    keys = [key.strip() for key in opened.text.splitlines()[-1].split("   ")]
    return dict(key.split(" ", 1) for key in keys if key)


def in_the_help(opened: Desk) -> dict[str, str]:
    """What the help says each key does."""
    rows: dict[str, str] = {}
    for line in opened.text.splitlines():
        slabs = line.split("▎")
        if len(slabs) < 3:
            continue
        key, *does = re.split(r" {2,}", slabs[1].strip())
        if does:
            rows[key] = does[0]
    return rows


async def open_help(opened: Desk, way_out: str = "back") -> None:
    """Open the help and wait for its own line of keys, which comes last."""
    await opened.press("question_mark")
    await opened.until(
        lambda: opened.shows_help and in_the_line(opened) == {"esc": way_out}, "the help"
    )


async def test_over_home_it_has_the_keys_of_home() -> None:
    async with desk(size=LARGE_WINDOW) as opened:
        await opened.until(lambda: opened.sees("? help", "q quit"), "the keys of Home")
        line = in_the_line(opened)
        await open_help(opened, "home")
        del line["?"]
        # Home has a key that quits, so ctrl+c is not said again.
        assert in_the_help(opened) == line | {"ctrl+p": "commands"}
        for words in ("Copy selected text", "Focus", "palette"):
            assert not opened.sees(words)
        await opened.press("escape")
        await opened.until(lambda: not opened.shows_help and opened.sees("q quit"), "Home")


async def test_over_a_task_it_has_the_keys_of_that_task_as_its_line_names_them(
    tmp_path: Path,
) -> None:
    file = tmp_path / "will.pdf"
    file.write_bytes(b"x")
    tasks = TaskModels.fresh(SettingsTaskState())
    tasks.backup.input_paths = [file]
    async with desk(size=LARGE_WINDOW, tasks=tasks) as opened:
        await opened.open_new_backup()
        # Once the files are counted, the keys change no more.
        await opened.until(lambda: opened.sees("1 file,", "w change folder", "? help"), "the keys")
        line = in_the_line(opened)
        assert len(line) > 5
        await open_help(opened)
        del line["?"]
        assert in_the_help(opened) == line | ALWAYS
        await opened.press("escape")
        await opened.until(lambda: opened.open_task == "backup", "New backup")
        assert opened.tasks.backup.input_paths == [file]
        assert not opened.shows_help


async def test_the_smallest_help_includes_shortcuts_hidden_on_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing in it can be scrolled with the keys, so what is below the edge would be lost."""
    monkeypatch.setattr("ethernity.app.desk.help.get_ethernity_version", lambda: "9.8.7")
    async with open_restore(tmp_path, VERSIONS, size=SMALLEST_WINDOW) as restore:
        opened = restore.desk
        await restore.wait_to_see("Restore files  r", "c changes", "? help")
        line = in_the_line(opened)
        await open_help(opened)
        assert "w" not in line
        del line["?"]
        assert in_the_help(opened) == line | {"w": "change folder"} | ALWAYS
        assert opened.sees(*TROUBLES, "keep every update.", "Ethernity 9.8.7")
        assert list(in_the_help(opened))[-2:] == ["ctrl+p", "ctrl+c"]
        assert in_the_help(opened)["w"] == "change folder"
