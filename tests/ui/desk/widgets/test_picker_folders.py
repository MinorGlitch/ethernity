"""The picker: going from folder to folder, typed paths, and folders that can't be read."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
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


@pytest.fixture
def records(tmp_path: Path) -> Path:
    return some_records(tmp_path.resolve())


@asynccontextmanager
async def open_picker(
    make: Callable[[], Picker], *, first: str = "legal/"
) -> AsyncIterator[OpenDialog]:
    async with open_dialog(make) as opened:
        await opened.wait_to_see(first)
        yield opened


async def test_it_reads_a_folder_only_when_it_is_opened_and_never_on_the_ui_thread(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path)
    read: list[Path] = []
    threads: set[int] = set()

    def read_folder(folder: Path) -> FolderListing:
        read.append(folder)
        threads.add(threading.get_ident())
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder)
    ) as opened:
        await opened.press("down", "down", "up", "up")
        assert read == [records]
        await opened.press("right")
        await opened.wait_to_see("will.pdf")
        assert read == [records, records / "legal"]
        assert threading.get_ident() not in threads


async def test_two_folders_opened_quickly_both_show_their_files(records: Path) -> None:
    (records / "letters" / "to-anna.txt").touch()
    release = threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder != records:
            wait_for_the_test(release, "the two folders")
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder)
    ) as opened:
        await opened.press("right", "down", "right")
        release.set()
        await opened.wait_to_see("will.pdf", "to-anna.txt")


@pytest.mark.parametrize("already_read", [True, False], ids=["open", "loading"])
async def test_making_a_folder_preserves_an_open_folder(records: Path, already_read: bool) -> None:
    release = threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records / "legal" and not already_read:
            wait_for_the_test(release, "the open folder")
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=records, takes="folders", read_folder=read_folder)
    ) as opened:
        await opened.press("right")
        if already_read:
            await opened.wait_to_see("will.pdf")
        await opened.press("n")
        await opened.type("zzz")
        await opened.press("enter")
        await opened.wait_to_light("zzz")
        release.set()
        await opened.wait_to_see("▾ legal/", "will.pdf")


async def test_an_open_folder_keeps_its_files_when_the_one_around_it_is_shown(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path.resolve())

    async with open_picker(
        lambda: Picker("Open", start=records.parent), first="records/"
    ) as opened:
        await opened.press("right")
        await opened.wait_to_see("legal/")
        await opened.press("down", "right")
        await opened.wait_to_see("will.pdf")
        await opened.press("slash")
        await opened.type("records")
        await opened.press("enter")
        await opened.wait_to_see(f"{os.sep}records/", "▾ legal/", "will.pdf")


async def test_the_folder_above_can_be_reached_and_the_one_left_is_lit(records: Path) -> None:
    async with open_picker(lambda: Picker("Open", start=records)) as opened:
        await opened.press("u")
        await opened.wait_to_light("records")
        assert opened.answers == []


async def test_what_is_known_about_a_row_comes_after_the_rows(records: Path) -> None:
    release = threading.Event()

    def describe(folder: Path) -> str | None:
        wait_for_the_test(release, "what is known about the rows")
        return "1 PDF" if folder.name == "legal" else None

    async with open_picker(lambda: Picker("Open", start=records, describe=describe)) as opened:
        assert not opened.sees("1 PDF")
        release.set()
        await opened.wait_to_see("1 PDF")


async def test_no_answer_is_taken_before_the_first_folder_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = some_records(tmp_path)
    release = threading.Event()

    def slow_root(paths: Sequence[Path]) -> Path:
        wait_for_the_test(release, "the first folder")
        return picker_root(paths)

    monkeypatch.setattr(picker, "picker_root", slow_root)

    async with open_picker(
        lambda: Picker("Save", start=records, takes="save", name="kit.pdf"), first="kit.pdf"
    ) as opened:
        await opened.press("enter", "tab", "full_stop", "u", "n")
        assert opened.answers == []
        assert not opened.sees("Name of the new folder")
        release.set()
        await opened.wait_to_see("legal/")
        await opened.press("tab", "enter")
        assert await opened.answer() == (records / "kit.pdf",)


# Folders that can't be read


def loaded_folders(folder: Path) -> FolderListing:
    rows = list_folder(folder).rows
    return FolderListing(
        rows=tuple(replace(row, problem="loaded") if row.folder else row for row in rows)
    )


async def test_a_loaded_folder_can_be_opened_but_never_chosen(records: Path) -> None:
    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=loaded_folders)
    ) as opened:
        await opened.wait_to_light("keys.kdbx")
        await opened.press("home", "right")
        await opened.wait_to_see("will.pdf", "loaded")
        await opened.press("enter")
        await opened.wait_to_see("legal/ can't be used: loaded")
        assert opened.answers == []

        await opened.press("down", "down", "down")
        await opened.wait_to_light("keys.kdbx")
        await opened.press("enter")
        assert await opened.answer() == (records / "keys.kdbx",)


async def test_marking_begins_on_the_first_row_that_can_be_chosen(records: Path) -> None:
    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=loaded_folders, several=True)
    ) as opened:
        await opened.wait_to_light("keys.kdbx")
        await opened.press("space", "enter")
        assert await opened.answer() == (records / "keys.kdbx",)


async def test_what_is_chosen_now_is_lit_also_when_it_can_not_be_chosen_again(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path)

    def read_folder(folder: Path) -> FolderListing:
        rows = list_folder(folder).rows
        return FolderListing(rows=tuple(replace(row, problem="loaded") for row in rows))

    def make() -> Picker:
        return Picker("Open", chosen=records / "letters", read_folder=read_folder)

    async with open_picker(make) as opened:
        await opened.wait_to_light("letters")


@needs_folder_rights
async def test_a_folder_that_can_not_be_opened_says_so(records: Path) -> None:
    (records / "letters").chmod(0)

    try:
        async with open_picker(lambda: Picker("Open", start=records)) as opened:
            await opened.press("down", "enter")
            await opened.wait_to_see("letters/ can't be opened.", "You may not have the right")
            assert opened.answers == []
            await opened.press("up")
            await opened.wait_until_gone("You may not have the right")
            await opened.press("down", "right")
            await opened.wait_to_see("letters/ can't be opened.")
    finally:
        (records / "letters").chmod(0o700)


async def test_a_start_in_a_folder_that_can_not_be_read_leaves_ways_on(tmp_path: Path) -> None:
    def read_folder(folder: Path) -> FolderListing:
        if folder == tmp_path:
            return FolderListing(problem="unreadable")
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=tmp_path, read_folder=read_folder), first="can't be opened."
    ) as opened:
        assert opened.answers == []
        await opened.press("slash")
        await opened.type(str(some_records(tmp_path)))
        await opened.press("enter")
        await opened.wait_to_see("legal/")


async def test_a_start_that_is_gone_shows_the_folder_it_was_in(records: Path) -> None:
    async with open_picker(lambda: Picker("Open", start=records / "gone")) as opened:
        assert opened.answers == []


async def test_an_empty_folder_says_that_it_is_empty(tmp_path: Path) -> None:
    async with open_picker(
        lambda: Picker("Open", start=tmp_path), first="Nothing is in this folder"
    ) as opened:
        assert opened.answers == []


async def test_a_link_with_a_trailing_space_opens_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(PROBLEM_WORDS, "link", "shortcut")
    records = some_records(tmp_path)
    (tmp_path / "start").mkdir()
    (tmp_path / "start" / "short-cut ").symlink_to(records)

    async with open_picker(
        lambda: Picker("Open", start=tmp_path / "start"), first="short-cut"
    ) as opened:
        await opened.press("enter")
        await opened.wait_to_see("legal/", "records/")
        assert opened.answers == []


async def test_a_link_to_itself_leads_nowhere(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to(tmp_path / "loop")

    async with open_picker(lambda: Picker("Open", start=tmp_path), first="loop") as opened:
        await opened.press("enter")
        await opened.wait_to_see("There is nothing at this path.")
        assert opened.answers == []


# Typed paths


async def test_a_typed_folder_opens_and_a_typed_file_is_taken(records: Path) -> None:
    async with open_picker(lambda: Picker("Open", start=records)) as opened:
        await opened.press("slash")
        assert opened.keys == "enter go there tab complete esc back"
        await opened.type("legal")
        await opened.press("enter")
        await opened.wait_to_see(f"records{os.sep}legal/", "will.pdf")
        assert opened.answers == []

        await opened.press("slash")
        await opened.type(str(records / "legal" / "will.pdf"))
        await opened.press("enter")
        assert await opened.answer() == (records.resolve() / "legal" / "will.pdf",)


async def test_a_typed_file_is_marked_where_several_are_taken(records: Path) -> None:
    async with open_picker(lambda: Picker("Open", start=records, several=True)) as opened:
        await opened.press("slash")
        await opened.type("legal/will.pdf")
        await opened.press("enter")
        await opened.wait_to_see("1 marked", f"records{os.sep}legal/")
        await opened.wait_to_light("will.pdf")
        await opened.press("enter")
        assert await opened.answer() == (records / "legal" / "will.pdf",)


async def test_the_home_folder_can_be_typed_and_tab_completes(
    tmp_path: Path, set_home: Callable[[Path], None]
) -> None:
    some_records(tmp_path)
    set_home(tmp_path)

    async with open_picker(lambda: Picker("Open", start=tmp_path), first="records/") as opened:
        await opened.press("slash")
        await opened.type("~/rec")
        await opened.wait_to_see("~/records")
        await opened.press("tab")
        await opened.type("leg")
        await opened.wait_to_see("~/records/legal/")
        await opened.press("tab", "enter")
        await opened.wait_to_see("will.pdf")


async def _cancel_typed_path(
    opened: OpenDialog, release: threading.Event, finished: threading.Event
) -> None:
    try:
        await opened.press("escape")
        await opened.wait_to_see("enter choose")
    finally:
        release.set()
    # Cancelling the worker can finish before the filesystem call returns.
    await opened.desk.until(
        lambda: finished.is_set() and all(worker.is_finished for worker in opened.host.workers),
        "the end of the typed path lookup",
    )
    await opened.press("down")
    assert opened.answers == []
    assert opened.sees("notes.txt", "enter choose")
    assert opened.lit == "letters"
    assert isinstance(opened.host.screen, Picker)
    assert opened.host.screen.refusal is None


@pytest.mark.parametrize("typed", ["notes.txt", "legal", "not-there"])
async def test_escape_stops_the_look_at_a_typed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    records = some_records(tmp_path)
    looking, release, looked = threading.Event(), threading.Event(), threading.Event()

    def slow_look(value: str, folder: Path) -> Path:
        looking.set()
        wait_for_the_test(release, "the look at the typed path")
        try:
            return resolve_picker_path(value, folder)
        finally:
            looked.set()

    monkeypatch.setattr(picker, "resolve_picker_path", slow_look)

    async with open_picker(lambda: Picker("Open", start=records)) as opened:
        await opened.press("slash")
        await opened.type(typed)
        await opened.press("enter")
        await opened.desk.until(looking.is_set, "the look")
        await _cancel_typed_path(opened, release, looked)


async def test_a_path_that_is_typed_while_the_first_list_comes_is_not_cut_off(
    tmp_path: Path,
) -> None:
    records = some_records(tmp_path.resolve())
    release, reading = threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records and not reading.is_set():
            reading.set()
            wait_for_the_test(release, "the first list")
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder), first="Type a path"
    ) as opened:
        try:
            await opened.desk.until(reading.is_set, "the first list to be read")
            await opened.press("slash")
            await opened.type("leg")
        finally:
            release.set()
        await opened.wait_to_see("notes.txt")
        await opened.type("al")
        await opened.press("enter")
        await opened.wait_to_see("will.pdf")


async def test_escape_stops_the_reading_of_a_typed_folder(records: Path) -> None:
    release, reading, was_read = threading.Event(), threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder != records / "legal":
            return list_folder(folder)
        reading.set()
        wait_for_the_test(release, "the typed folder")
        try:
            return list_folder(folder)
        finally:
            was_read.set()

    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder)
    ) as opened:
        await opened.press("slash")
        await opened.type("legal")
        await opened.press("enter")
        await opened.desk.until(reading.is_set, "the folder to be read")
        await _cancel_typed_path(opened, release, was_read)


async def test_escape_from_the_path_line_does_not_stop_the_folder_above(records: Path) -> None:
    release, reading = threading.Event(), threading.Event()

    def read_folder(folder: Path) -> FolderListing:
        if folder == records.parent:
            reading.set()
            wait_for_the_test(release, "the folder above")
        return list_folder(folder)

    async with open_picker(
        lambda: Picker("Open", start=records, read_folder=read_folder)
    ) as opened:
        await opened.press("u")
        await opened.desk.until(reading.is_set, "the folder to be read")
        await opened.press("slash", "escape")
        release.set()
        await opened.wait_to_light("records")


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
async def test_a_wrong_path_says_why_and_stays_to_be_corrected(
    tmp_path: Path, typed: str, words: str
) -> None:
    records = some_records(tmp_path)
    if typed.startswith("~") and _makes_up_a_home_for(typed):
        words = "There is nothing at this path."

    async with open_picker(lambda: Picker("Open", start=records, takes="folders")) as opened:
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


# Names and the window


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such names")
async def test_no_name_or_path_sends_a_code_to_the_terminal(tmp_path: Path) -> None:
    strange = tmp_path / "tax\x1b]0;hi\x1b\\es"
    records = some_records(strange)
    (records / "a\nb[red].txt").touch()

    async with open_picker(lambda: Picker("Open", start=records, takes="files")) as opened:
        await opened.wait_to_see("tax\ufffd]0;hi\ufffd\\es/records/", "a\ufffdb[red].txt")
        for keys in (["u"], ["slash"], ["escape", "enter"]):
            await opened.press(*keys)
            assert "\x1b" not in opened.desk.text


@in_windows(SMALLEST_WINDOW, LARGE_WINDOW)
async def test_a_long_folder_and_a_long_path_leave_every_line_in_view(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    folder = tmp_path / ("w" * 60) / ("界" * 40)
    folder.mkdir(parents=True)
    for number in range(100):
        (folder / f"{number:03}.pdf").touch()

    async with open_dialog(lambda: Picker("Open", start=folder), size=size) as opened:
        await opened.wait_to_see("Open", "000.pdf", "...", "Type a path", "esc close")
        assert not opened.sees("099.pdf")
        assert opened.sees("界/")
