"""Help: what gets printed, what each task is for, what to do when something is wrong, the keys."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules

import pytest
from textual.binding import Binding
from textual.dom import DOMNode

from ethernity.app import desk as desk_package
from ethernity.app.desk import setup
from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.home import HOME_TASKS
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_story import task_story
from tests.support.desk import Desk, desk
from tests.support.desk_backup import on_the_desk

# So high that the whole help is on screen.
WHOLE = (120, 200)


async def open_help(opened: Desk) -> str:
    """Open the help, and get its words with one space between them."""
    await opened.press("question_mark")
    await opened.until(
        lambda: opened.shows_help and opened.sees("Your files, encrypted"), "the help"
    )
    await opened.settle()
    return " ".join(opened.text.split())


@dataclass(frozen=True)
class WholeHelp:
    """The help over Home, all of it on screen."""

    text: str
    # What the app calls a key.
    key_name: Callable[[Binding], str]

    @property
    def words(self) -> str:
        """All words, with one space between them."""
        return " ".join(self.text.split())


@cache
def whole_help() -> WholeHelp:
    """Open the help once for all tests that only read it."""

    async def read() -> WholeHelp:
        async with desk(size=WHOLE) as opened:
            await open_help(opened)
            return WholeHelp(opened.text, opened.app.get_key_display)

    return asyncio.run(read())


def test_it_tells_what_every_paper_is_and_what_to_do_when_one_is_lost() -> None:
    words = whole_help().words
    for paper in ("Backup", "Update", "Recovery guide", "Recovery sheet", "Recovery kit"):
        assert paper in words
    assert "Keep the original and the newest update" in words
    for trouble in ("A sheet is lost", "A page won't scan", "Someone has a sheet"):
        assert trouble in words


def test_it_tells_the_story_of_every_task_as_home_does() -> None:
    words = whole_help().words
    for row in HOME_TASKS:
        assert f"{row.name} {task_story(row.task, None).lines[0]}" in words


def told() -> dict[str, dict[str, str]]:
    """What the help says each key does, by place."""
    places: dict[str, dict[str, str]] = {}
    lines = whole_help().text.splitlines()
    begin = next(at for at, line in enumerate(lines) if line.split() == ["Keys"])
    for line in lines[begin + 1 :]:
        key, *does = re.split(r" {2,}", line.strip(" ▎█▁▂▃▄▅▆▇"))
        if does and places:
            places[list(places)[-1]][key] = does[0]
        elif key:
            places[key] = {}
    return places


def test_it_says_that_ctrl_c_quits_and_has_no_words_of_textuals_own() -> None:
    everywhere = told()["Everywhere"]
    assert everywhere["ctrl+c"] == "quit"
    assert everywhere["tab"] == "next"
    assert everywhere["esc"] == "home"
    assert "Copy selected text" not in whole_help().text
    assert "Focus" not in whole_help().text


def test_the_keys_beside_the_next_steps_of_a_result_are_in_the_help() -> None:
    keys = told()["While it works, and the result"]
    assert keys["o"] == "open the PDFs"
    assert keys["t"] == "test a printed page"
    assert keys["y"] == "copy the fingerprint"


def test_the_folder_and_the_changes_have_one_line_each_for_an_opened_backup() -> None:
    keys = told()
    assert keys["An opened backup"]["w"] == "change folder"
    assert keys["An opened backup"]["c"] == "changes, all files"
    assert "w" not in keys["Restore"]


def test_the_keys_for_choosing_a_file_are_in_the_help() -> None:
    keys = told()["Choosing a file or folder"]
    assert keys["n"] == "new folder"
    assert keys["u"] == "folder above"
    assert keys["."] == "this folder"
    assert keys["x"] == "none"
    assert keys["/"] == "type a path"


def classes_with_keys() -> list[type[DOMNode]]:
    """Everything in the desk that has keys of its own.

    The first setup is left out: it tells its keys itself, and is over once the help can be opened.
    """
    names = [module.name for module in iter_modules(desk_package.__path__)]
    modules = [
        import_module(f"{desk_package.__name__}.{name}") for name in names if name != "__main__"
    ]
    return [
        kind
        for module in modules
        for kind in vars(module).values()
        if isinstance(kind, type)
        and issubclass(kind, DOMNode)
        and kind.__module__ == module.__name__
        and "BINDINGS" in vars(kind)
        and module is not setup
    ]


@pytest.mark.parametrize("kind", classes_with_keys(), ids=lambda kind: kind.__name__)
def test_every_key_of_the_desk_is_in_the_help(kind: type[DOMNode]) -> None:
    """When this fails for a new key, its class is missing in the places that help.py lists."""
    rows = [(key, does) for place in told().values() for key, does in place.items()]
    for binding in Binding.make_bindings(kind.BINDINGS):
        key = binding.key if "+" in binding.key else whole_help().key_name(binding)
        if binding.group is not None:
            words = binding.group.description
            assert any(key in keys and words in does.split(", ") for keys, does in rows)
        elif binding.description:
            words = binding.description
            assert any(
                key == own and words.lower() in does.lower().split(", ") for own, does in rows
            ), f"{key} {words}"
        else:
            assert key in [own for own, _ in rows]


@on_the_desk
async def test_it_names_the_commands_and_the_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ethernity.app.desk.help.get_ethernity_version", lambda: "9.8.7")
    async with desk(size=WHOLE) as opened:
        words = await open_help(opened)
        assert "ctrl+p commands" in words
        assert "Ethernity 9.8.7" in words


@on_the_desk
async def test_it_can_be_read_to_the_end_with_the_arrows_and_the_end_key() -> None:
    async with desk(size=(116, 34)) as opened:
        await open_help(opened)
        assert opened.sees("What gets printed")
        assert not opened.sees("save again")
        await opened.press("down", "down", "down", "down")
        await opened.until(lambda: not opened.sees("What gets printed"), "the first line to go")
        await opened.press("end")
        await opened.until(lambda: opened.sees("save again"), "the end of the help")


@on_the_desk
async def test_over_a_task_it_goes_back_to_what_was_there(tmp_path: Path) -> None:
    file = tmp_path / "will.pdf"
    file.write_bytes(b"x")
    tasks = TaskModels.fresh(SettingsTaskState())
    tasks.backup.input_paths = [file]
    async with desk(tasks=tasks) as opened:
        await opened.open_new_backup()
        await open_help(opened)
        await opened.press("escape")
        await opened.until(lambda: opened.open_task == "backup", "New backup")
        assert opened.tasks.backup.input_paths == [file]
        assert not opened.shows_help
