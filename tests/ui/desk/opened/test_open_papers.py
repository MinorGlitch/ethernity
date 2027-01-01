"""The papers of a backup on screen while it is read and unlocked, and what is still needed."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from ethernity.app.desk.opening.backup_files import PagesToAdd
from ethernity.app.desk.opening.backup_snapshot import (
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    Way,
)
from ethernity.app.desk.opening.read_files import Began, Expected, FileCodes
from tests.support.opened_backup import (
    PAGES_MISSING,
    WRONG_PASSPHRASE,
    HeldLook,
    MadeUp,
    OpenedBackup,
    Reader,
    locked_snapshot,
    open_backup,
    open_snapshot,
    photo,
    photos,
    shard_in,
    sheet,
    steps_of,
)
from tests.support.samples import (
    HIGH_WINDOW,
    HUGE_WINDOW,
    LARGE_WINDOW,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
)

NEEDED = ("Every page", "Shards", "Passphrase")
UNREADABLE = OpenProblem(
    "SOURCE_UNREADABLE",
    "These pages can't be read",
    "The files may be damaged, or not be scans at all.",
    (Way("choose_another", "Choose something else"),),
)


def _failed(problem: OpenProblem = PAGES_MISSING) -> OpenBackupSnapshot:
    return open_snapshot(phase="failed", versions=(), newest_works=False, problem=problem)


def _source(folder: Path) -> BackupSource:
    """A backup in this folder, so that the files beside it can be chosen."""
    return BackupSource("folder", (folder / "will",))


@asynccontextmanager
async def _being_read(
    folder: Path, read: MadeUp, *, size: tuple[int, int] = USUAL_WINDOW
) -> AsyncIterator[OpenedBackup]:
    """A backup whose reading is held back, so that the test tells the steps itself."""
    read.end.clear()
    async with open_backup(folder, read=read, source=_source(folder), size=size) as opened:
        try:
            await opened.wait_to_see("Reading", "Still reading it")
            yield opened
        finally:
            read.end.set()


@asynccontextmanager
async def _with_missing_pages(
    folder: Path, found: Sequence[FileCodes], *, size: tuple[int, int] = USUAL_WINDOW
) -> AsyncIterator[OpenedBackup]:
    """A backup of which only these files were there."""
    read = MadeUp(_failed())
    async with _being_read(folder, read, size=size) as opened:
        opened.tell(*steps_of(found))
        await opened.wait_to_see(f"{sum(file.page_codes for file in found)} of 70 codes")
        read.end.set()
        await opened.wait_to_see("not readable", "Pages")
        yield opened


@asynccontextmanager
async def _nothing_open(folder: Path, read: Reader) -> AsyncIterator[OpenedBackup]:
    (folder / "will").mkdir()
    async with open_backup(folder, read=read) as opened:
        opened.host.animation_level = "none"
        await opened.wait_to_see("Open a backup", *NEEDED, "+", "or")
        yield opened


async def test_what_a_backup_needs_is_gone_at_once_when_one_is_opened(tmp_path: Path) -> None:
    (tmp_path / "second").mkdir()
    read = MadeUp(locked_snapshot(), held=True)
    async with _nothing_open(tmp_path, read) as opened:
        try:
            await opened.open("will")
            await opened.wait_to_see("will/", "Still reading it")
            assert not any(map(opened.sees, NEEDED))
            opened.tell(photo(1))
            await opened.wait_to_see("9 of 70 codes")
            # Another one is opened in place of it, and nothing is open in between either.
            previous = opened.host.opened_backup.number
            await opened.open("second")
            await opened.wait_to_see("second/", "Still reading it")
            await opened.wait_until_gone("9 of 70 codes")
            assert opened.host.opened_backup.number != previous
            opened.tell(photo(1), number=previous)
            await opened.desk.settle()
            assert not opened.sees("9 of 70 codes")
            opened.tell(photo(2))
            await opened.wait_to_see("9 of 70 codes")
        finally:
            read.end.set()
        await opened.wait_to_see("No shards yet", "any shard")
        assert not any(map(opened.sees, NEEDED))


async def test_what_a_backup_needs_is_gone_while_pasted_text_is_read(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(), held=True)
    async with _nothing_open(tmp_path, read) as opened:
        try:
            await opened.press("t")
            await opened.wait_to_see("Type or paste the text", "ctrl+s open it")
            await opened.type("some words")
            await opened.press("ctrl+s")
            await opened.back()
            await opened.wait_to_see("Reading", "Still reading it")
            # Text has no files, so there is nothing to draw until it is read.
            assert not any(map(opened.sees, (*NEEDED, "+")))
        finally:
            read.end.set()
        await opened.wait_to_see("No shards yet")
        assert not any(map(opened.sees, NEEDED))


# While it is read


async def test_the_papers_fill_in_as_the_files_are_read(tmp_path: Path) -> None:
    first, second, *others = photos()
    async with _being_read(tmp_path, MadeUp(locked_snapshot()), size=SMALLEST_WINDOW) as opened:
        opened.tell(Expected(tuple(page.file for page in (first, second, *others))))
        await opened.wait_to_see("photo-1", "photo-8")
        assert not opened.sees("codes")
        opened.tell(Began(first.file))
        await opened.wait_to_see("■ photo-1")
        opened.tell(first)
        await opened.wait_to_see("✓ 9 codes", "9 of 70 codes", "photo-2")
        assert not opened.sees("photo-1")
        opened.tell(Began(second.file), second)
        await opened.wait_to_see("18 of 70 codes", "photo-3")
        # A page that was not read yet is not called missing.
        assert not opened.sees("page 3")


# Missing pages


async def test_a_missing_page_keeps_its_place_until_it_is_read(tmp_path: Path) -> None:
    file = tmp_path / "later.jpg"
    file.write_bytes(b"a photo")
    read = MadeUp(_failed(), locked_snapshot())
    async with _being_read(tmp_path, read) as opened:
        opened.tell(*steps_of(photos(without=[4])))
        read.end.set()
        await opened.wait_to_see("Page 4 is missing")
        read.end.clear()
        await opened.press("a")
        await opened.wait_to_see("Load more pages", "esc close")
        await opened.pick("Load more pages", "later.jpg")
        await opened.wait_to_see("Still reading it", "61 of 70 codes", "page 4")
        opened.tell(replace(photo(4), file=file))
        await opened.wait_to_see("70 of 70 codes")
        assert not opened.sees("page 4")
        read.end.set()
        await opened.wait_to_see("signed, locked", "Backup 8 pages", "No shards yet")


async def test_a_page_with_unread_codes_asks_for_a_better_scan(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, photos(partly={4: 7})) as opened:
        await opened.wait_to_see("68 of 70 codes", "! 7 of 9")
        await opened.wait_to_see("Some codes could not be read", "Add a better scan  a")
        assert opened.panel == "papers"
        # The page is there, so no page is missing.
        assert not opened.sees("page 4")


# Shards


async def test_the_next_shard_comes_in_place_of_a_wrong_one(tmp_path: Path) -> None:
    other, right = tmp_path / "other.png", tmp_path / "right.png"
    for file in (other, right):
        file.write_bytes(b"a scan")
    read = MadeUp(
        locked_snapshot(),
        locked_snapshot(sheet(2, file=other, fault="another_backup")),
        locked_snapshot(sheet(1, file=right)),
    )
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("No shards yet")
        assert not any(map(opened.sees, NEEDED))
        await opened.press("a")
        await opened.pick("Load shards", "other.png")
        await opened.wait_to_see("× Shard 2", "From another backup", "No shards yet", "any shard")
        await opened.press("a")
        await opened.pick("Load shards", "right.png")
        await opened.wait_to_see("✓ Shard 1", "1 of 2 shards", "shard 2 or 3")
        assert not opened.sees("From another")
        assert read.readings[-1].sheet_files == (right,)


async def test_a_shard_that_is_read_fills_its_place_and_the_last_one_unlocks(
    tmp_path: Path,
) -> None:
    file = tmp_path / "second.png"
    file.write_bytes(b"a scan")
    read = MadeUp(locked_snapshot(sheet(1)), open_snapshot())
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("Unlock", "1 of 2 shards", "shard 2 or 3")
        opened.tell(*steps_of(photos()))
        read.end.clear()
        await opened.press("a")
        await opened.pick("Load shards", "second.png")
        opened.tell(Expected((file,), as_shards=True), Began(file))
        await opened.wait_to_see("Still reading it", "■ second")
        assert not opened.sees("Unlocking")
        opened.tell(shard_in(file, 2))
        await opened.wait_until_gone("■ second")
        # It was read, but not checked yet. So it is not called good, and nothing is unlocked.
        await opened.wait_to_see("Shard 2", "1 of 2 shards", "Still reading it")
        assert not opened.sees("✓ Shard 2") and not opened.sees("Unlocking")
        opened.tell_unlocking(locked_snapshot(sheet(1), sheet(2, file=file)))
        await opened.wait_to_see("✓ Shard 1", "✓ Shard 2", "slow on purpose", "● Unlocking it")
        assert opened.panel == "papers"
        read.end.set()
        await opened.wait_to_see("signed, unlocked", "newest you loaded")
        assert opened.panel == "restore"


async def test_a_shard_of_another_backup_never_looks_accepted(tmp_path: Path) -> None:
    file = tmp_path / "other.png"
    file.write_bytes(b"a scan")
    checked = locked_snapshot(sheet(1), sheet(2, file=file, fault="another_backup"))
    read = MadeUp(locked_snapshot(sheet(1)), checked)
    async with open_backup(
        tmp_path, read=read, source=_source(tmp_path), size=LARGE_WINDOW
    ) as opened:
        await opened.wait_to_see("1 of 2 shards", "shard 2 or 3")
        opened.tell(*steps_of(photos()))
        read.end.clear()
        await opened.press("a")
        await opened.pick("Load shards", "other.png")
        opened.tell(*steps_of([shard_in(file, 2, backup=b"another")], as_shards=True))
        for ended in (False, True):
            if ended:
                read.end.set()
                await opened.wait_until_gone("Still reading it")
            await opened.wait_to_see("× Shard 2", "From another backup")
            await opened.wait_to_see("1 of 2 shards", "shard 2 or 3")
            assert not opened.sees("✓ Shard 2") and not opened.sees("Unlocking")


# Unlocking


async def test_the_try_after_a_wrong_passphrase_shows_that_it_unlocks(tmp_path: Path) -> None:
    wrong = locked_snapshot(problem=WRONG_PASSPHRASE)
    read = MadeUp(locked_snapshot(), wrong, open_snapshot())
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("No shards yet")
        opened.tell(*steps_of(photos()))
        await opened.type_passphrase("wrong words")
        await opened.wait_to_see("This didn't open the backup", "esc close")
        read.end.clear()
        await opened.type(" and more")
        await opened.press("enter")
        await opened.back()
        await opened.wait_to_see("● Still reading it", "Backup 8 pages")
        assert not opened.sees("Unlocking") and "shards" not in opened.desk.text.replace(
            "Replace shards", ""
        )
        opened.tell_unlocking(locked_snapshot())
        await opened.wait_to_see("Unlocking", "slow on purpose", "● Unlocking it", "Backup 8 pages")
        assert not opened.sees("Still reading it")
        read.end.set()
        await opened.wait_to_see("signed, unlocked", "newest you loaded")


async def test_only_what_unlocks_says_so_when_new_pages_come(tmp_path: Path) -> None:
    (tmp_path / "update-03").mkdir()
    read = MadeUp(locked_snapshot(), open_snapshot())
    look = HeldLook(lambda paths: PagesToAdd(tuple(paths)))
    async with open_backup(
        tmp_path, task="add_files", read=read, check=look, source=_source(tmp_path)
    ) as opened:
        await opened.wait_to_see("No shards yet")
        await opened.type_passphrase("words")
        await opened.wait_to_see("Yes, load it")
        # As if the worker had told it late.
        opened.tell_unlocking(locked_snapshot())
        read.end.clear()
        try:
            await opened.press("y")
            await opened.pick("Load the newer update", "update-03")
            await look.begin()
            await opened.wait_to_see("● Still reading it", "Reading")
            assert not opened.sees("Unlock") and not opened.sees("slow on purpose")
            assert "shards" not in opened.desk.text.replace("Replace shards", "")
        finally:
            look.end.set()
        await opened.desk.until(lambda: len(read.readings) == 3, "the reading of all pages")
        assert opened.sees("● Still reading it") and not opened.sees("Unlock")
        opened.tell_unlocking(locked_snapshot())
        await opened.wait_to_see("Unlocking", "slow on purpose", "● Unlocking it")
        assert not opened.sees("Still reading it")
        read.end.set()
        await opened.wait_to_see("signed, unlocked", "Did you ever print")


# Which panel


async def test_another_problem_is_told_in_words_without_the_papers(tmp_path: Path) -> None:
    read = MadeUp(_failed(UNREADABLE))
    async with _being_read(tmp_path, read) as opened:
        opened.tell(Expected((photo(1).file,)), Began(photo(1).file))
        assert opened.panel == "papers"
        read.end.set()
        await opened.wait_to_see("These pages can't be read", "The files may be damaged")
        assert opened.panel == "problem"
        assert opened.something_has_the_focus


async def test_the_focus_goes_along_when_another_panel_comes_in_front(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=MadeUp(_failed()), source=_source(tmp_path)) as opened:
        await opened.wait_to_see("Some pages are missing", "The backup needs every page.")
        assert opened.panel == "problem"
        opened.tell(*steps_of(photos(without=[4])))
        await opened.wait_to_see("Page 4 is missing", "Add page 4")
        assert opened.panel == "papers"
        assert opened.something_has_the_focus
        assert "Add page 4" in opened.lit_words
        await opened.press("down")
        assert "Type its text" in opened.lit_words


async def test_the_papers_follow_the_size_of_the_window(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, photos(without=[4]), size=HUGE_WINDOW) as opened:
        await opened.wait_to_see("page 4", "9 codes")
        for size in (SMALLEST_WINDOW, HIGH_WINDOW, LARGE_WINDOW):
            await opened.desk.resize(*size)
            await opened.wait_to_see(
                "61 of 70 codes", "page 4", "Page 4 is missing", "Add page 4  a"
            )
            assert opened.panel == "papers", size
            assert opened.something_has_the_focus, size
