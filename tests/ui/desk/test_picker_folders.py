"""The picker: going from folder to folder, typed paths, and folders that can't be read."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.file_rows import PROBLEM_WORDS, FolderListing, list_folder
from ethernity.app.desk.widgets import picker
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.path_selection import picker_root, resolve_picker_path
from tests.support.commands import needs_folder_rights
from tests.support.desk import OpenDialog, open_dialog, some_records
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, in_windows
from tests.support.waiting import wait_for_the_test


def with_picker(
    make: Callable[[], Picker],
    check: Callable[[OpenDialog], Awaitable[None]],
    *,
    first: str = "legal/",
) -> None:
    async def run() -> None:
        async with open_dialog(make) as opened:
            await opened.wait_to_see(first)
            await check(opened)

    asyncio.run(run())


def test_it_reads_a_folder_only_when_it_is_opened_and_never_on_the_ui_thread(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path)
    read: list[Path] = []
    threads: set[int] = set()

    def read_folder(folder: Path) -> FolderListing:
        read.append(folder)
        threads.add(threading.get_ident())
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.press("down", "down", "up", "up")
        assert read == [records]
        await opened.press("right")
        await opened.wait_to_see("will.pdf")
        assert read == [records, records / "legal"]
        assert threading.get_ident() not in threads

    with_picker(lambda: Picker("Open", start=records, read_folder=read_folder), check)


def test_two_folders_opened_quickly_both_show_their_files(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    (records / "letters" / "to-anna.txt").touch()
    release = threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder != records:
            wait_for_the_test(release, "the two folders")
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.press("right", "down", "right")
        release.set()
        await opened.wait_to_see("will.pdf", "to-anna.txt")

    with_picker(lambda: Picker("Open", start=records, read_folder=read_folder), check)


def test_an_open_folder_keeps_its_files_when_a_new_one_is_made(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    async def check(opened: OpenDialog) -> None:
        await opened.press("right")
        await opened.wait_to_see("will.pdf")
        await opened.press("n")
        await opened.type("zzz")
        await opened.press("enter")
        await opened.wait_to_light("zzz")
        assert opened.sees("▾ legal/", "will.pdf")

    with_picker(lambda: Picker("Open", start=records, takes="folders"), check)


def test_a_folder_still_being_read_gets_its_files_when_a_new_one_is_made(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    release = threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records / "legal":
            wait_for_the_test(release, "the open folder")
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.press("right", "n")
        await opened.type("zzz")
        await opened.press("enter")
        await opened.wait_to_light("zzz")
        release.set()
        await opened.wait_to_see("▾ legal/", "will.pdf")

    with_picker(
        lambda: Picker("Open", start=records, takes="folders", read_folder=read_folder), check
    )


def test_an_open_folder_keeps_its_files_when_the_one_around_it_is_shown(tmp_path: Path) -> None:
    records = some_records(tmp_path.resolve())

    async def check(opened: OpenDialog) -> None:
        await opened.press("right")
        await opened.wait_to_see("legal/")
        await opened.press("down", "right")
        await opened.wait_to_see("will.pdf")
        await opened.press("slash")
        await opened.type("records")
        await opened.press("enter")
        await opened.wait_to_see(f"{os.sep}records/", "▾ legal/", "will.pdf")

    with_picker(lambda: Picker("Open", start=records.parent), check, first="records/")


def test_the_folder_above_can_be_reached_and_the_one_left_is_lit(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    async def check(opened: OpenDialog) -> None:
        await opened.press("u")
        await opened.wait_to_light("records")
        assert opened.answers == []

    with_picker(lambda: Picker("Open", start=records), check)


def test_what_is_known_about_a_row_comes_after_the_rows(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    release = threading.Event()

    def describe(folder: Path) -> str | None:
        wait_for_the_test(release, "what is known about the rows")
        return "1 PDF" if folder.name == "legal" else None

    async def check(opened: OpenDialog) -> None:
        assert not opened.sees("1 PDF")
        release.set()
        await opened.wait_to_see("1 PDF")

    with_picker(lambda: Picker("Open", start=records, describe=describe), check)


def test_no_answer_is_taken_before_the_first_folder_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = some_records(tmp_path)
    release = threading.Event()

    def slow_root(paths: Sequence[Path]) -> Path:
        wait_for_the_test(release, "the first folder")
        return picker_root(paths)

    monkeypatch.setattr(picker, "picker_root", slow_root)

    async def check(opened: OpenDialog) -> None:
        await opened.press("enter", "tab", "full_stop", "u", "n")
        assert opened.answers == []
        assert not opened.sees("Name of the new folder")
        release.set()
        await opened.wait_to_see("legal/")
        await opened.press("tab", "enter")
        assert await opened.answer() == (records / "kit.pdf",)

    with_picker(
        lambda: Picker("Save", start=records, takes="save", name="kit.pdf"), check, first="kit.pdf"
    )


# Folders that can't be read


def test_a_loaded_folder_can_be_opened_but_never_chosen(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    def read_folder(folder: Path) -> FolderListing:
        rows = list_folder(folder).rows
        return FolderListing(
            rows=tuple(replace(row, problem="loaded") if row.folder else row for row in rows)
        )

    async def check(opened: OpenDialog) -> None:
        await opened.press("home", "right")
        await opened.wait_to_see("will.pdf", "loaded")
        await opened.press("enter")
        await opened.wait_to_see("legal/ can't be used: loaded")
        assert opened.answers == []

    with_picker(lambda: Picker("Open", start=records, read_folder=read_folder), check)


@pytest.mark.parametrize("several", [False, True], ids=["one", "several"])
def test_it_begins_on_the_first_row_that_can_be_chosen(tmp_path: Path, several: bool) -> None:
    records = some_records(tmp_path)

    def read_folder(folder: Path) -> FolderListing:
        rows = list_folder(folder).rows
        return FolderListing(
            rows=tuple(replace(row, problem="loaded") if row.folder else row for row in rows)
        )

    def make() -> Picker:
        return Picker("Open", start=records, read_folder=read_folder, several=several)

    async def check(opened: OpenDialog) -> None:
        await opened.wait_to_light("keys.kdbx")
        await opened.press("space" if several else "enter", *(["enter"] if several else []))
        assert await opened.answer() == (records / "keys.kdbx",)

    with_picker(make, check)


def test_what_is_chosen_now_is_lit_also_when_it_can_not_be_chosen_again(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    def read_folder(folder: Path) -> FolderListing:
        rows = list_folder(folder).rows
        return FolderListing(rows=tuple(replace(row, problem="loaded") for row in rows))

    async def check(opened: OpenDialog) -> None:
        await opened.wait_to_light("letters")

    def make() -> Picker:
        return Picker("Open", chosen=records / "letters", read_folder=read_folder)

    with_picker(make, check)


@needs_folder_rights
def test_a_folder_that_can_not_be_opened_says_so(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    (records / "letters").chmod(0)

    async def check(opened: OpenDialog) -> None:
        await opened.press("down", "enter")
        await opened.wait_to_see("letters/ can't be opened.", "You may not have the right")
        assert opened.answers == []
        await opened.press("up")
        await opened.wait_until_gone("You may not have the right")
        await opened.press("down", "right")
        await opened.wait_to_see("letters/ can't be opened.")

    try:
        with_picker(lambda: Picker("Open", start=records), check)
    finally:
        (records / "letters").chmod(0o700)


def test_a_start_in_a_folder_that_can_not_be_read_leaves_ways_on(tmp_path: Path) -> None:
    def read_folder(folder: Path) -> FolderListing:
        if folder == tmp_path:
            return FolderListing(problem="unreadable")
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        assert opened.answers == []
        await opened.press("slash")
        await opened.type(str(some_records(tmp_path)))
        await opened.press("enter")
        await opened.wait_to_see("legal/")

    with_picker(
        lambda: Picker("Open", start=tmp_path, read_folder=read_folder),
        check,
        first="can't be opened.",
    )


def test_a_start_that_is_gone_shows_the_folder_it_was_in(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    with_picker(lambda: Picker("Open", start=records / "gone"), _nothing_answered)


async def _nothing_answered(opened: OpenDialog) -> None:
    assert opened.answers == []


def test_an_empty_folder_says_that_it_is_empty(tmp_path: Path) -> None:
    with_picker(
        lambda: Picker("Open", start=tmp_path), _nothing_answered, first="Nothing is in this folder"
    )


def test_a_link_leads_to_the_folder_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PROBLEM_WORDS, "link", "shortcut")
    records = some_records(tmp_path)
    (tmp_path / "start").mkdir()
    (tmp_path / "start" / "short-cut").symlink_to(records)

    async def check(opened: OpenDialog) -> None:
        await opened.press("enter")
        await opened.wait_to_see("legal/", "records/")
        assert opened.answers == []

    with_picker(lambda: Picker("Open", start=tmp_path / "start"), check, first="short-cut")


def test_a_link_with_a_space_at_its_end_leads_on_too(tmp_path: Path) -> None:
    records = some_records(tmp_path)
    (tmp_path / "start").mkdir()
    (tmp_path / "start" / "short-cut ").symlink_to(records)

    async def check(opened: OpenDialog) -> None:
        await opened.press("enter")
        await opened.wait_to_see("legal/", "records/")

    with_picker(lambda: Picker("Open", start=tmp_path / "start"), check, first="short-cut")


def test_a_link_to_itself_leads_nowhere(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to(tmp_path / "loop")

    async def check(opened: OpenDialog) -> None:
        await opened.press("enter")
        await opened.wait_to_see("There is nothing at this path.")
        assert opened.answers == []

    with_picker(lambda: Picker("Open", start=tmp_path), check, first="loop")


# Typed paths


def test_a_typed_folder_is_shown_and_not_taken(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        assert opened.keys == "enter go there tab complete esc back"
        await opened.type("legal")
        await opened.press("enter")
        await opened.wait_to_see(f"records{os.sep}legal/", "will.pdf")
        assert opened.answers == []

    with_picker(lambda: Picker("Open", start=records), check)


def test_a_typed_file_is_taken(tmp_path: Path) -> None:
    records = some_records(tmp_path)

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type(str(records / "legal" / "will.pdf"))
        await opened.press("enter")
        assert await opened.answer() == (records.resolve() / "legal" / "will.pdf",)

    with_picker(lambda: Picker("Open", start=records), check)


def test_a_typed_file_is_marked_where_several_are_taken(tmp_path: Path) -> None:
    records = some_records(tmp_path).resolve()

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type("legal/will.pdf")
        await opened.press("enter")
        await opened.wait_to_see("1 marked", f"records{os.sep}legal/")
        await opened.wait_to_light("will.pdf")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)

    with_picker(lambda: Picker("Open", start=records, several=True), check)


def test_the_home_folder_can_be_typed_and_tab_completes(
    tmp_path: Path, set_home: Callable[[Path], None]
) -> None:
    some_records(tmp_path)
    set_home(tmp_path)

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type("~/rec")
        await opened.wait_to_see("~/records")
        await opened.press("tab")
        await opened.type("leg")
        await opened.wait_to_see("~/records/legal/")
        await opened.press("tab", "enter")
        await opened.wait_to_see("will.pdf")

    with_picker(lambda: Picker("Open", start=tmp_path), check, first="records/")


@pytest.mark.parametrize("typed", ["notes.txt", "legal", "not-there"])
def test_escape_stops_the_look_at_a_typed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    records = some_records(tmp_path)
    looking, release, looked = threading.Event(), threading.Event(), threading.Event()

    def slow_look(value: str, folder: Path) -> Path:
        looking.set()
        wait_for_the_test(release, "the look at the typed path")
        looked.set()
        return resolve_picker_path(value, folder)

    monkeypatch.setattr(picker, "resolve_picker_path", slow_look)

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type(typed)
        await opened.press("enter")
        await opened.desk.until(looking.is_set, "the look")
        await opened.press("escape")
        await opened.wait_to_see("enter choose")
        before = opened.desk.text
        release.set()
        await opened.desk.until(looked.is_set, "the end of the look")
        await opened.desk.settle()
        assert opened.answers == []
        assert opened.desk.text == before

    with_picker(lambda: Picker("Open", start=records), check)


def test_a_path_that_is_typed_while_the_first_list_comes_is_not_cut_off(tmp_path: Path) -> None:
    records = some_records(tmp_path.resolve())
    release, reading = threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records and not reading.is_set():
            reading.set()
            wait_for_the_test(release, "the first list")
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.desk.until(reading.is_set, "the first list to be read")
        await opened.press("slash")
        await opened.type("leg")
        release.set()
        await opened.wait_to_see("notes.txt")
        await opened.type("al")
        await opened.press("enter")
        await opened.wait_to_see("will.pdf")

    with_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder), check, first="Type a path"
    )


def test_escape_stops_the_reading_of_a_typed_folder(tmp_path: Path) -> None:
    records = some_records(tmp_path.resolve())
    release, reading, was_read = threading.Event(), threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records / "legal":
            reading.set()
            wait_for_the_test(release, "the typed folder")
            was_read.set()
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type("legal")
        await opened.press("enter")
        await opened.desk.until(reading.is_set, "the folder to be read")
        await opened.press("escape")
        await opened.wait_to_see("enter choose")
        release.set()
        await opened.desk.until(was_read.is_set, "the end of the reading")
        await opened.desk.settle()
        assert opened.sees("notes.txt")

    with_picker(lambda: Picker("Open", start=records, read_folder=read_folder), check)


def test_escape_from_the_path_line_does_not_stop_the_folder_above(tmp_path: Path) -> None:
    records = some_records(tmp_path.resolve())
    release, reading = threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records.parent:
            reading.set()
            wait_for_the_test(release, "the folder above")
        return list_folder(folder)

    async def check(opened: OpenDialog) -> None:
        await opened.press("u")
        await opened.desk.until(reading.is_set, "the folder to be read")
        await opened.press("slash", "escape")
        release.set()
        await opened.wait_to_light("records")

    with_picker(lambda: Picker("Open", start=records, read_folder=read_folder), check)


def _makes_up_a_home_for(name: str) -> bool:
    """Whether this system names a home folder for somebody who isn't there. Windows can."""
    try:
        Path(name).expanduser()
    except RuntimeError:
        return False
    return True


@pytest.mark.parametrize(
    ("typed", "words"),
    [
        ("not-there", "There is nothing at this path."),
        ("~nobody-has-this-name/x", "There is no such home folder."),
        ("notes.txt", "This is a file. Choose a folder."),
        (" ", "Enter a file or folder path."),
    ],
)
def test_a_wrong_path_says_why_and_stays_to_be_corrected(
    tmp_path: Path, typed: str, words: str
) -> None:
    records = some_records(tmp_path)
    if typed.startswith("~") and _makes_up_a_home_for(typed):
        words = "There is nothing at this path."

    async def check(opened: OpenDialog) -> None:
        await opened.press("slash")
        await opened.type(typed)
        await opened.press("enter")
        await opened.wait_to_see(words)
        assert opened.answers == []
        await opened.press("backspace")
        await opened.wait_until_gone(words)
        await opened.press("escape")
        await opened.wait_to_see("enter choose")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal",)

    with_picker(lambda: Picker("Open", start=records, takes="folders"), check)


# Names and the window


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
def test_no_name_or_path_sends_a_code_to_the_terminal(tmp_path: Path) -> None:
    strange = tmp_path / "tax\x1b]0;hi\x1b\\es"
    records = some_records(strange)
    (records / "a\nb[red].txt").touch()

    async def check(opened: OpenDialog) -> None:
        await opened.wait_to_see("tax\ufffd]0;hi\ufffd\\es/records/", "a\ufffdb[red].txt")
        for keys in (["u"], ["slash"], ["escape", "enter"]):
            await opened.press(*keys)
            assert "\x1b" not in opened.desk.text

    with_picker(lambda: Picker("Open", start=records, takes="files"), check)


@in_windows(SMALLEST_WINDOW, LARGE_WINDOW)
def test_a_long_folder_and_a_long_path_leave_every_line_in_view(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    folder = tmp_path / ("w" * 60) / ("界" * 40)
    folder.mkdir(parents=True)
    for number in range(100):
        (folder / f"{number:03}.pdf").touch()

    async def run() -> None:
        async with open_dialog(lambda: Picker("Open", start=folder), size=size) as opened:
            await opened.wait_to_see("Open", "000.pdf", "...", "Type a path", "esc close")
            assert not opened.sees("099.pdf")
            assert opened.sees("界/")

    asyncio.run(run())
