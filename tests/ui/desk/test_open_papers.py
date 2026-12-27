"""The papers of a backup on screen while it is read and unlocked, and what is still needed."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest import mock

import pytest
from textual import on

from ethernity.app.desk.open_desk import OpenDesk
from ethernity.app.desk.papers import PaperSketches, SeenDesign
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_files import PagesToAdd
from ethernity.tasks.backup_snapshot import (
    BackupReading,
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    WayOn,
)
from ethernity.tasks.read_files import Began, Expected, FileCodes
from tests.support.desk import SamplePage, wait_for_the_test
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import Host
from tests.support.desk_open import (
    WRONG_PASSPHRASE,
    HeldLook,
    MadeUp,
    OpenBackupDesk,
    Reader,
    locked_snapshot,
    open_backup,
    open_snapshot,
    sheet,
)
from tests.support.desk_papers import (
    PAGES_MISSING,
    one_pdf,
    photo,
    photos,
    shard_in,
    steps_of,
    things_in,
)

SIZES = [(116, 34), (120, 36), (160, 45), (116, 60), (205, 54), (300, 90)]
# In these windows the papers are so narrow that the shorter words for a wrong shard are taken.
NARROW = SIZES[:2] + SIZES[3:4]
WIDE = (160, 45)
NEEDED = ("Every page", "Shards", "Passphrase")
UNREADABLE = OpenProblem(
    "SOURCE_UNREADABLE",
    "These pages can't be read",
    "The files may be damaged, or not be scans at all.",
    (WayOn("choose_another", "Choose something else"),),
)


def _failed(problem: OpenProblem = PAGES_MISSING) -> OpenBackupSnapshot:
    return open_snapshot(phase="failed", versions=(), newest_works=False, problem=problem)


def _source(folder: Path) -> BackupSource:
    """A backup in this folder, so that the files beside it can be chosen."""
    return BackupSource("folder", (folder / "will",))


@asynccontextmanager
async def _being_read(
    folder: Path, read: MadeUp, *, size: tuple[int, int] = (120, 36)
) -> AsyncIterator[OpenBackupDesk]:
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
    folder: Path, found: Sequence[FileCodes], *, size: tuple[int, int] = (120, 36)
) -> AsyncIterator[OpenBackupDesk]:
    """A backup of which only these files were there."""
    read = MadeUp(_failed())
    async with _being_read(folder, read, size=size) as opened:
        opened.tell(*steps_of(found))
        await opened.wait_to_see(f"{sum(file.page_codes for file in found)} of 70 codes")
        read.end.set()
        await opened.wait_to_see("not readable", "Pages")
        yield opened


async def _add_shard(opened: OpenBackupDesk, folder: Path) -> None:
    """Load a shard for the backup that is open. What is found then is up to the test."""
    (folder / "shard.png").write_bytes(b"a scan")
    await opened.press("a")
    await opened.pick("Load shards", "shard.png")


# While nothing is open


@asynccontextmanager
async def _nothing_open(
    folder: Path, read: Reader, *, size: tuple[int, int] = (120, 36)
) -> AsyncIterator[OpenBackupDesk]:
    (folder / "will").mkdir()
    async with open_backup(folder, read=read, size=size) as opened:
        opened.host.animation_level = "none"
        await opened.wait_to_see("Open a backup", *NEEDED, "+", "or")
        yield opened


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_it_shows_what_a_backup_needs_above_the_two_ways_to_open_one(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    async with _nothing_open(tmp_path, MadeUp(locked_snapshot()), size=size) as opened:
        await opened.wait_to_see(
            "Open a folder, scans or PDFs", "Type the text of the recovery guide"
        )
        assert opened.panel == "papers"
        assert "Open a folder, scans or PDFs" in opened.lit_words
        pages, shards, key = things_in(opened.papers)
        assert pages.right < shards.x and shards.right < key.x
        assert key.width >= 19 and key.width == 19 * key.height // 8
        lines = opened.desk.text.split("\n")
        ways = next(at for at, line in enumerate(lines) if "Open a folder, scans or PDFs" in line)
        assert ways > next(at for at, line in enumerate(lines) if NEEDED[0] in line)
        assert "sheet" not in opened.desk.text.lower()


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_the_papers_of_a_backup_come_where_the_faint_ones_were(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    """The room for the pile stays the same from nothing open until the backup is unlocked."""
    loaded = sheet(1, file=tmp_path / "shard.png")
    read = MadeUp(locked_snapshot(), locked_snapshot(loaded), held=True)
    async with _nothing_open(tmp_path, read, size=size) as opened:
        room, (pages, shards, _) = opened.room_for_papers, things_in(opened.papers)
        try:
            await opened.open("will")
            await opened.wait_to_see("Reading", "Still reading it")
            assert things_in(opened.papers) == []
            for step in steps_of(photos()):
                opened.tell(step)
            await opened.wait_to_see("70 of 70 codes")
        finally:
            read.end.set()
        await opened.wait_to_see("No shards yet", "any shard", "8 pages")
        assert opened.room_for_papers == room
        assert things_in(opened.papers)[0] == pages
        await _add_shard(opened, tmp_path)
        await opened.wait_to_see("1 of 2 shards", "✓ Shard 1", "8 pages")
        assert opened.room_for_papers == room
        pile, shard = things_in(opened.papers)
        assert pile == pages
        assert (shard.offset, shard.height) == (shards.offset, shards.height)


@on_the_desk
async def test_the_papers_that_are_read_have_their_labels_in_the_smallest_window(
    tmp_path: Path,
) -> None:
    async with _being_read(tmp_path, MadeUp(locked_snapshot()), size=SIZES[0]) as opened:
        steps = list(steps_of(photos()))
        opened.tell(*steps[: 1 + 2 * 4 + 1])
        await opened.wait_to_see("36 of 70 codes", "✓ 9 codes", "■ photo-5", "photo-6", "photo-8")


SKETCHES = PaperSketches(first_page=SamplePage(), page=SamplePage(), shard=SamplePage())


@on_the_desk
async def test_the_picture_does_not_wait_for_a_design_that_was_seen_before(tmp_path: Path) -> None:
    usual = BackupTaskState()
    seen = SeenDesign(usual.design, usual.paper_size, SKETCHES)
    read: list[str] = []

    def sketch(design: str, paper_size: str) -> PaperSketches:
        read.append(design)
        return PaperSketches()

    async with open_backup(tmp_path, seen=seen, sketch=sketch) as opened:
        await opened.wait_to_see(*NEEDED)
    assert read == []


@on_the_desk
async def test_another_design_than_the_one_seen_before_is_read(tmp_path: Path) -> None:
    other, held = SeenDesign("another", "A4", SKETCHES), Event()

    def sketch(design: str, paper_size: str) -> PaperSketches:
        wait_for_the_test(held, "the design")
        return SKETCHES

    async with open_backup(tmp_path, seen=other, sketch=sketch) as opened:
        try:
            await opened.wait_to_see("Nothing is open yet", "Open a backup first")
            # The look of the other design is never shown.
            assert not any(map(opened.sees, NEEDED))
        finally:
            held.set()
        await opened.wait_to_see(*NEEDED)


class HostOfDesigns(Host):
    """Notes every design that a screen has read."""

    def __init__(self) -> None:
        super().__init__()
        self.read: list[SeenDesign] = []

    @on(OpenDesk.DesignSeen)
    def note_design(self, message: OpenDesk.DesignSeen) -> None:
        self.read.append(message.seen)


@on_the_desk
async def test_the_app_keeps_the_design_from_one_visit_to_the_next(tmp_path: Path) -> None:
    host = HostOfDesigns()
    async with open_backup(tmp_path, host=host) as opened:
        await opened.wait_to_see(*NEEDED)
        await opened.desk.until(lambda: len(host.read) == 1, "the design")
        for _ in range(2):
            await opened.go_home()
            await opened.press("r")
            await opened.wait_to_see(*NEEDED)
            await opened.desk.settle()
        assert len(host.read) == 1


@on_the_desk
async def test_what_a_backup_needs_is_gone_at_once_when_one_is_opened(tmp_path: Path) -> None:
    (tmp_path / "second").mkdir()
    read = MadeUp(locked_snapshot(), held=True)
    async with _nothing_open(tmp_path, read) as opened:
        shown = opened.papers_from_now_on()
        try:
            await opened.open("will")
            await opened.wait_to_see("will/", "Still reading it")
            assert not any(map(opened.sees, NEEDED))
            assert things_in(opened.papers) == []
            opened.tell(photo(1))
            await opened.wait_to_see("9 of 70 codes")
            # Another one is opened in place of it, and nothing is open in between either.
            await opened.open("second")
            await opened.wait_to_see("second/", "Still reading it")
            await opened.wait_until_gone("9 of 70 codes")
        finally:
            read.end.set()
        await opened.wait_to_see("No shards yet", "any shard")
        assert len(shown) >= 4
        assert [facts for facts in shown if facts.needed is not None] == []
        assert not any(map(opened.sees, NEEDED))


@on_the_desk
async def test_what_a_backup_needs_is_gone_while_pasted_text_is_read(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(), held=True)
    async with _nothing_open(tmp_path, read) as opened:
        shown = opened.papers_from_now_on()
        try:
            await opened.press("t")
            await opened.wait_to_see("Type or paste the text", "ctrl+s open it")
            await opened.type("some words")
            await opened.press("ctrl+s")
            await opened.back()
            await opened.wait_to_see("Reading", "Still reading it")
            # Text has no files, so there is nothing to draw until it is read.
            assert things_in(opened.papers) == []
            assert not any(map(opened.sees, (*NEEDED, "+")))
        finally:
            read.end.set()
        await opened.wait_to_see("No shards yet")
        assert shown and all(facts.needed is None for facts in shown)


@on_the_desk
async def test_it_is_not_shown_when_a_backup_was_open_already(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot())
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("No shards yet", "any shard")
        assert len(opened.papers_so_far) > 1
        assert all(facts.needed is None for facts in opened.papers_so_far)


# While it is read


@on_the_desk
async def test_the_papers_fill_in_as_the_files_are_read(tmp_path: Path) -> None:
    first, second, *others = photos()
    async with _being_read(tmp_path, MadeUp(locked_snapshot()), size=WIDE) as opened:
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


@on_the_desk
async def test_a_step_of_a_backup_that_is_no_longer_open_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "second").mkdir()
    async with _being_read(tmp_path, MadeUp(locked_snapshot())) as opened:
        before = opened.host.opened_backup.number
        await opened.open("second")
        await opened.wait_to_see("second/", "Still reading it")
        opened.tell(photo(1), number=before)
        opened.tell(photo(2))
        # With the first one it would be 18.
        await opened.wait_to_see("9 of 70 codes")
        assert opened.host.opened_backup.number != before


@on_the_desk
async def test_the_papers_of_one_backup_are_gone_when_another_is_opened(tmp_path: Path) -> None:
    (tmp_path / "second").mkdir()
    async with _being_read(tmp_path, MadeUp(locked_snapshot())) as opened:
        opened.tell(photo(1))
        await opened.wait_to_see("9 of 70 codes")
        await opened.open("second")
        await opened.wait_to_see("second/", "Still reading it")
        await opened.wait_until_gone("9 of 70 codes")


# Missing pages


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_a_missing_page_has_its_place_and_is_asked_for(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    async with _with_missing_pages(tmp_path, photos(without=[4]), size=size) as opened:
        await opened.wait_to_see("61 of 70 codes", "page 4", "Page 4 is missing", "Add page 4  a")
        assert opened.panel == "papers"
        assert opened.something_has_the_focus


@on_the_desk
async def test_the_button_and_its_key_lead_to_adding_the_missing_page(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, photos(without=[4])) as opened:
        await opened.wait_to_see("Page 4 is missing")
        await opened.press("a")
        await opened.wait_to_see("Load more pages", "esc close")


@pytest.mark.parametrize(
    "without, words, button",
    [
        ((3, 4), "Pages 3 and 4 are missing", "Add pages 3 and 4"),
        ((3, 5, 6), "Pages 3, 5 and 6 are missing", "Add pages 3, 5 and 6"),
        ((3, 4, 5, 6), "4 pages are missing", "Add the missing pages"),
    ],
)
@on_the_desk
async def test_up_to_three_missing_pages_are_named(
    tmp_path: Path, without: tuple[int, ...], words: str, button: str
) -> None:
    async with _with_missing_pages(tmp_path, photos(without=without)) as opened:
        await opened.wait_to_see(words, button, *(f"page {number}" for number in without))


@on_the_desk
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
        await opened.pick("Load more pages", "later.jpg")
        await opened.wait_to_see("Still reading it", "61 of 70 codes", "page 4")
        opened.tell(replace(photo(4), file=file))
        await opened.wait_to_see("70 of 70 codes")
        assert not opened.sees("page 4")
        read.end.set()
        await opened.wait_to_see("signed, locked", "Backup 8 pages", "No shards yet")


@on_the_desk
async def test_a_page_with_unread_codes_asks_for_a_better_scan(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, photos(partly={4: 7})) as opened:
        await opened.wait_to_see("68 of 70 codes", "! 7 of 9")
        await opened.wait_to_see("Some codes could not be read", "Add a better scan  a")
        assert opened.panel == "papers"
        # The page is there, so no page is missing.
        assert not opened.sees("page 4")


@pytest.mark.parametrize("numbers", [(1,), (2,), (1, 5)], ids=str)
@on_the_desk
async def test_a_page_is_not_named_when_its_number_is_not_sure(
    tmp_path: Path, numbers: tuple[int, ...]
) -> None:
    found = [photo(number) for number in numbers]
    async with _with_missing_pages(tmp_path, found) as opened:
        await opened.wait_to_see("Some pages are missing", "Add the missing pages  a")
        assert opened.panel == "papers"
        assert re.search(r"[Pp]ages? \d", opened.desk.text) is None


@on_the_desk
async def test_of_a_single_pdf_only_the_codes_are_counted(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, [one_pdf(61)]) as opened:
        await opened.wait_to_see("61 of 70 codes", "Some pages are missing")
        await opened.wait_to_see("Add the missing pages  a")
        assert opened.panel == "papers"
        assert re.search(r"[Pp]ages? \d", opened.desk.text) is None


# Shards


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_without_a_shard_there_is_one_place_for_any(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    async with _being_read(tmp_path, read := MadeUp(locked_snapshot()), size=size) as opened:
        opened.tell(*steps_of(photos()))
        read.end.set()
        await opened.wait_to_see("No shards yet", "any shard", "8 pages", "Load shards")
        await opened.wait_to_see("The first one shows how many you need")
        assert opened.desk.text.count("any shard") == 1
        assert opened.panel == "papers"


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_every_shard_that_is_needed_has_a_place(
    tmp_path: Path, size: tuple[int, int]
) -> None:
    read = MadeUp(locked_snapshot(sheet(1, needed=3, total=5)))
    async with _being_read(tmp_path, read, size=size) as opened:
        opened.tell(*steps_of(photos()))
        read.end.set()
        await opened.wait_to_see("1 of 3 shards", "✓ Shard 1", "Any 2 of shards 2, 3, 4 and 5")
        assert opened.desk.text.count("any shard") == 2


@on_the_desk
async def test_many_places_are_drawn_as_one(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(sheet(1, needed=10, total=12)))
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("1 of 10 shards", "9 more", "Any 9 of shards 2-12")
        assert not opened.sees("any shard")


@pytest.mark.parametrize("size", SIZES)
@on_the_desk
async def test_a_wrong_shard_keeps_its_place_open(tmp_path: Path, size: tuple[int, int]) -> None:
    fault = "Another backup" if size in NARROW else "From another backup"
    read = MadeUp(locked_snapshot(sheet(1), sheet(2, fault="another_backup")))
    async with open_backup(tmp_path, read=read, source=_source(tmp_path), size=size) as opened:
        await opened.wait_to_see("1 of 2 shards", "✓ Shard 1", "× Shard 2", fault)
        # Its place can be filled by either of the others. The words can take two lines.
        await opened.wait_to_see("shard", "2 or 3")
        assert not opened.sees("✓ Shard 2")


@on_the_desk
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
        await opened.press("a")
        await opened.pick("Load shards", "other.png")
        await opened.wait_to_see("× Shard 2", "From another backup", "No shards yet", "any shard")
        await opened.press("a")
        await opened.pick("Load shards", "right.png")
        await opened.wait_to_see("✓ Shard 1", "1 of 2 shards", "shard 2 or 3")
        assert not opened.sees("From another")
        assert read.readings[-1].sheet_files == (right,)


@on_the_desk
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


@on_the_desk
async def test_a_shard_of_another_backup_never_looks_accepted(tmp_path: Path) -> None:
    file = tmp_path / "other.png"
    file.write_bytes(b"a scan")
    checked = locked_snapshot(sheet(1), sheet(2, file=file, fault="another_backup"))
    read = MadeUp(locked_snapshot(sheet(1)), checked)
    async with open_backup(tmp_path, read=read, source=_source(tmp_path), size=WIDE) as opened:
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


@on_the_desk
async def test_the_first_reading_shows_that_it_unlocks_too(tmp_path: Path) -> None:
    async with _being_read(tmp_path, MadeUp(open_snapshot())) as opened:
        opened.tell(*steps_of(photos()))
        await opened.wait_to_see("70 of 70 codes", "Still reading it")
        opened.tell_unlocking(locked_snapshot(sheet(1), sheet(2)))
        await opened.wait_to_see("Unlocking", "slow on purpose", "● Unlocking it", "Backup 8 pages")
        assert not opened.sees("Still reading it")
        assert opened.something_has_the_focus


@on_the_desk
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


@on_the_desk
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


@on_the_desk
async def test_a_locked_backup_speaks_of_shards_and_never_of_sheets(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(sheet(1), sheet(2, fault="another_backup")))
    async with open_backup(tmp_path, read=read, source=_source(tmp_path)) as opened:
        await opened.wait_to_see("× Shard 2", "Load shards")
        assert "sheet" not in opened.desk.text.lower()


# Which panel


@on_the_desk
async def test_another_problem_is_told_in_words_without_the_papers(tmp_path: Path) -> None:
    read = MadeUp(_failed(UNREADABLE))
    async with _being_read(tmp_path, read) as opened:
        opened.tell(Expected((photo(1).file,)), Began(photo(1).file))
        assert opened.panel == "papers"
        read.end.set()
        await opened.wait_to_see("These pages can't be read", "The files may be damaged")
        assert opened.panel == "problem"
        assert opened.something_has_the_focus


@on_the_desk
async def test_the_focus_goes_along_when_another_panel_comes_in_front(tmp_path: Path) -> None:
    async with open_backup(tmp_path, read=MadeUp(_failed()), source=_source(tmp_path)) as opened:
        await opened.wait_to_see("The backup needs every page.")
        assert opened.panel == "problem"
        opened.tell(*steps_of(photos(without=[4])))
        await opened.wait_to_see("Page 4 is missing", "Add page 4")
        assert opened.panel == "papers"
        assert opened.something_has_the_focus
        assert "Add page 4" in opened.lit_words
        await opened.press("down")
        assert "Type its text" in opened.lit_words


@on_the_desk
async def test_what_was_found_comes_after_every_step_of_the_reading(tmp_path: Path) -> None:
    steps = 40 * tuple(steps_of(photos()))
    order: list[str] = []

    def read(reading: BackupReading) -> OpenBackupSnapshot:
        assert reading.tell is not None
        for step in steps:
            reading.tell(step)
        return locked_snapshot()

    host = Host()
    backup = host.opened_backup
    note, store = backup.note, backup.store
    with (
        mock.patch.object(backup, "note", lambda step: (order.append("step"), note(step))),
        mock.patch.object(
            backup, "store", lambda *found: (order.append("found"), store(*found))[1]
        ),
    ):
        async with open_backup(tmp_path, read=read, source=_source(tmp_path), host=host) as opened:
            await opened.wait_to_see("signed, locked", "Backup 8 pages")
            assert order == ["step"] * len(steps) + ["found"]


@on_the_desk
async def test_missing_pages_are_told_in_words_when_no_file_was_told(tmp_path: Path) -> None:
    # As with typed text, which has no files.
    async with open_backup(tmp_path, read=MadeUp(_failed()), source=_source(tmp_path)) as opened:
        await opened.wait_to_see("Some pages are missing", "The backup needs every page.")
        assert opened.panel == "problem"


@on_the_desk
async def test_the_papers_follow_the_size_of_the_window(tmp_path: Path) -> None:
    async with _with_missing_pages(tmp_path, photos(without=[4]), size=(300, 90)) as opened:
        await opened.wait_to_see("page 4", "9 codes")
        for size in [*reversed(SIZES), *SIZES]:
            await opened.desk.resize(*size)
            await opened.wait_to_see("61 of 70 codes", "page 4", "Page 4 is missing", "Add page 4")
