"""The picker: what each kind of question takes for an answer."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from ethernity.app.desk.widgets.picker import Picker
from tests.support.desk import OpenDialog, open_dialog, some_records

Check = Callable[[OpenDialog, Path], Awaitable[None]]


def with_picker(folder: Path, check: Check, **options: object) -> None:
    """Open a picker in the folder with some records."""

    async def run() -> None:
        records = some_records(folder)
        options.setdefault("start", records)
        async with open_dialog(lambda: Picker("Which one?", **options)) as opened:  # type: ignore[arg-type]
            await opened.wait_for_dialog("Which one?")
            await opened.wait_to_see("legal/", "notes.txt")
            await check(opened, records)

    asyncio.run(run())


# A folder or a file


def test_enter_takes_the_lit_folder_or_file(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        assert opened.lit == "legal"
        assert opened.keys == "↑↓ move enter choose → open folder esc close"
        await opened.press("enter")
        assert await opened.answer() == (records / "legal",)

    with_picker(tmp_path, check)


def test_a_click_takes_a_file(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.click("notes.txt")
        assert await opened.answer() == (records / "notes.txt",)

    with_picker(tmp_path, check)


def test_escape_takes_nothing(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("down", "escape")
        assert await opened.answer() is None

    with_picker(tmp_path, check)


def test_opening_a_folder_never_takes_it(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("right")
        await opened.wait_to_see("will.pdf")
        assert opened.answers == []
        await opened.press("down", "enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)

    with_picker(tmp_path, check)


def test_the_folder_on_show_can_be_taken_too(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("full_stop")
        assert await opened.answer() == (records,)

    with_picker(tmp_path, check)


# Only files


def test_where_a_file_is_wanted_enter_opens_a_folder(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        assert not opened.sees("This folder")
        await opened.press("enter")
        await opened.wait_to_see("will.pdf")
        assert opened.answers == []
        await opened.press("down", "enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)

    with_picker(tmp_path, check, takes="files")


# Only folders


def test_where_a_folder_is_wanted_a_file_says_why_it_is_not_taken(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("end", "enter")
        await opened.wait_to_see("notes.txt can't be used: not a folder")
        assert opened.answers == []
        # The words go away with the next row.
        await opened.press("home")
        await opened.wait_until_gone("can't be used")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal",)

    with_picker(tmp_path, check, takes="folders")


def test_a_new_folder_is_made_and_lit(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("n")
        await opened.wait_to_see("Name of the new folder")
        await opened.type("legal")
        await opened.press("enter")
        await opened.wait_to_see("There is already something with this name")
        await opened.type("-2026")
        await opened.press("enter")
        await opened.wait_to_light("legal-2026")
        assert (records / "legal-2026").is_dir()
        assert opened.answers == []
        await opened.press("enter")
        assert await opened.answer() == (records / "legal-2026",)

    with_picker(tmp_path, check, takes="folders")


def test_a_new_folder_needs_a_plain_name(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        before = sorted(tmp_path.rglob("*"))
        for name in (".", "..", "one/two", " "):
            await opened.press("n")
            await opened.type(name)
            await opened.press("enter")
            await opened.wait_to_see("Type a name, without a folder in it.")
            assert sorted(tmp_path.rglob("*")) == before, name
            await opened.press("escape")
            await opened.wait_until_gone("Type a name")
            assert opened.answers == [], name

    with_picker(tmp_path, check, takes="folders")


def test_a_choice_that_need_not_be_made_can_be_taken_back(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.click("Automatic")
        assert await opened.answer() == ()

    with_picker(tmp_path, check, takes="folders", nothing="Automatic")


def test_what_is_chosen_already_is_lit_when_it_opens(tmp_path: Path) -> None:
    async def run() -> None:
        records = some_records(tmp_path)
        for number in range(60):
            (records / f"a{number:02}").mkdir()
        chosen = records / "letters"
        async with open_dialog(lambda: Picker("Which one?", takes="folders", chosen=chosen)) as now:
            await now.wait_to_light("letters")
            await now.wait_to_see("letters/")
            assert not now.sees("a00/")
            await now.press("enter")
            assert await now.answer() == (chosen,)

    asyncio.run(run())


# Several at once


def test_several_are_marked_with_space_and_taken_together(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        assert opened.keys == "space mark ↑↓ move → open folder enter choose esc close"
        await opened.press("space", "end", "space")
        await opened.wait_to_see("2 marked")
        await opened.press("up", "space", "space")
        assert opened.sees("2 marked")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal", records / "notes.txt")

    with_picker(tmp_path, check, several=True)


def test_with_no_mark_enter_takes_the_lit_one(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("end", "enter")
        assert await opened.answer() == (records / "notes.txt",)

    with_picker(tmp_path, check, several=True)


def test_where_files_are_wanted_space_opens_a_folder_and_does_not_mark_it(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("space")
        await opened.wait_to_see("will.pdf")
        assert not opened.sees("marked")
        await opened.press("down", "space")
        await opened.wait_to_see("1 marked")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)

    with_picker(tmp_path, check, takes="files", several=True)


def test_a_file_can_be_left_out_of_a_marked_folder(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        (records / "legal" / "deed.pdf").touch()
        (records / "legal" / "trust.pdf").touch()
        await opened.press("space", "right")
        await opened.wait_to_see("deed.pdf")
        await opened.press("down", "space")
        await opened.wait_to_see("2 marked")
        await opened.press("enter")
        assert await opened.answer() == (
            records / "legal" / "trust.pdf",
            records / "legal" / "will.pdf",
        )

    with_picker(tmp_path, check, several=True)


# Save as


def test_a_key_is_only_named_where_it_works(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        # The name has the focus, and takes every letter.
        assert opened.sees("New folder", "Folder above")
        assert not opened.sees("n New folder")
        assert not opened.sees("u Folder above")
        await opened.press("tab")
        await opened.wait_to_see("/ Type a path", "n New folder", "u Folder above")
        await opened.press("n")
        await opened.wait_to_see("Name of the new folder")
        await opened.wait_until_gone("u Folder above")

    with_picker(tmp_path, check, takes="save", name="kit.pdf")


def test_new_folder_can_be_clicked_while_the_name_is_typed(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.click("New folder")
        await opened.wait_to_see("Name of the new folder", "kit.pdf")

    with_picker(tmp_path, check, takes="save", name="kit.pdf")


def test_saving_takes_the_folder_on_show_and_the_typed_name(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        assert opened.sees("kit.pdf")
        await opened.press("enter")
        assert await opened.answer() == (records / "kit.pdf",)

    with_picker(tmp_path, check, takes="save", name="kit.pdf")


def test_enter_on_a_folder_saves_in_there(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("tab")
        await opened.press("enter")
        await opened.wait_to_see(f"records{os.sep}legal/")
        assert opened.answers == []
        await opened.press("tab")
        await opened.type("new.pdf")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal" / "new.pdf",)

    with_picker(tmp_path, check, takes="save", name="kit.pdf")


def test_a_file_gives_its_name_and_its_folder_to_the_new_one(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.press("tab", "right")
        await opened.wait_to_see("will.pdf")
        await opened.press("down", "enter")
        await opened.wait_to_see(f"records{os.sep}legal/")
        assert opened.answers == []
        await opened.press("enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)

    with_picker(tmp_path, check, takes="save", name="kit.pdf")


@pytest.mark.parametrize(
    ("name", "words"),
    [("", "Type a name"), ("..", "Type a name"), ("legal", "This is the name of a folder")],
)
def test_a_name_that_no_file_can_have_is_refused(tmp_path: Path, name: str, words: str) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        if name:
            await opened.type(name)
        await opened.press("enter")
        await opened.wait_to_see(words)
        assert opened.answers == []

    with_picker(tmp_path, check, takes="save")


def test_a_whole_path_in_the_place_of_the_name_goes_to_its_folder_first(tmp_path: Path) -> None:
    async def check(opened: OpenDialog, records: Path) -> None:
        await opened.type("letters/new.pdf")
        await opened.press("enter")
        await opened.wait_to_see(f"records{os.sep}letters/")
        assert opened.answers == []
        await opened.press("enter")
        assert await opened.answer() == (records / "letters" / "new.pdf",)

    with_picker(tmp_path, check, takes="save")
