"""Help: the keys of the screen it opened from, and what to do when something is wrong."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ethernity.app.desk.app import TaskModels
from ethernity.tasks.settings import SettingsTaskState
from tests.support.desk import Desk, desk
from tests.support.desk_backup import on_the_desk
from tests.support.desk_pictures import MANY_FILES
from tests.support.desk_restore import open_restore, with_versions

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
# The windows a layout is checked in, from the smallest to a very large one.
WINDOWS = [(116, 34), (120, 36), (160, 45), (116, 60), (205, 54), (300, 90)]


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


@on_the_desk
async def test_over_home_it_has_the_keys_of_home() -> None:
    async with desk(size=(160, 45)) as opened:
        await opened.until(lambda: opened.sees("? help", "q quit"), "the keys of Home")
        line = in_the_line(opened)
        await open_help(opened, "home")
        del line["?"]
        # Home has a key that quits, so ctrl+c is not said again.
        assert in_the_help(opened) == line | {"ctrl+p": "commands"}


@on_the_desk
async def test_over_a_task_it_has_the_keys_of_that_task_as_its_line_names_them(
    tmp_path: Path,
) -> None:
    file = tmp_path / "will.pdf"
    file.write_bytes(b"x")
    tasks = TaskModels.fresh(SettingsTaskState())
    tasks.backup.input_paths = [file]
    async with desk(size=(160, 45), tasks=tasks) as opened:
        await opened.open_new_backup()
        # Once the files are counted, the keys change no more.
        await opened.until(lambda: opened.sees("1 file,", "w change folder", "? help"), "the keys")
        line = in_the_line(opened)
        assert len(line) > 5
        await open_help(opened)
        del line["?"]
        assert in_the_help(opened) == line | ALWAYS


@on_the_desk
async def test_a_key_that_has_no_room_in_the_line_is_in_the_help(tmp_path: Path) -> None:
    async with open_restore(tmp_path, VERSIONS, size=(116, 34)) as restore:
        opened = restore.desk
        await restore.wait_to_see("Restore files  r", "c changes", "? help")
        line = in_the_line(opened)
        assert "w" not in line
        await open_help(opened)
        told = in_the_help(opened)
        assert told["w"] == "change folder"
        del line["?"]
        assert told == line | {"w": "change folder"} | ALWAYS


@on_the_desk
async def test_it_has_no_words_of_textuals_own() -> None:
    async with desk() as opened:
        await open_help(opened, "home")
        assert not opened.sees("Copy selected text")
        assert not opened.sees("Focus")
        assert not opened.sees("palette")


@pytest.mark.parametrize("size", WINDOWS, ids=lambda size: f"{size[0]}x{size[1]}")
@on_the_desk
async def test_all_of_it_is_on_one_page_in_every_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    """Nothing in it can be scrolled with the keys, so what is below the edge would be lost."""
    monkeypatch.setattr("ethernity.app.desk.help.get_ethernity_version", lambda: "9.8.7")
    async with open_restore(tmp_path, VERSIONS, size=size) as restore:
        opened = restore.desk
        await restore.wait_to_see("Restore files  r", "c changes", "? help")
        await open_help(opened)
        assert opened.sees(*TROUBLES, "keep every update.", "Ethernity 9.8.7")
        assert list(in_the_help(opened))[-2:] == ["ctrl+p", "ctrl+c"]
        assert in_the_help(opened)["w"] == "change folder"


@on_the_desk
async def test_from_home_esc_leads_home_and_from_a_task_back_to_it(tmp_path: Path) -> None:
    file = tmp_path / "will.pdf"
    file.write_bytes(b"x")
    tasks = TaskModels.fresh(SettingsTaskState())
    tasks.backup.input_paths = [file]
    async with desk(tasks=tasks) as opened:
        await open_help(opened, "home")
        await opened.press("escape")
        await opened.until(lambda: not opened.shows_help and opened.sees("q quit"), "Home")

        await opened.open_new_backup()
        await open_help(opened)
        await opened.press("escape")
        await opened.until(lambda: opened.open_task == "backup", "New backup")
        assert opened.tasks.backup.input_paths == [file]
        assert not opened.shows_help
