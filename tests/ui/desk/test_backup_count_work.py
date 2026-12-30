"""How often New backup reads and packs the marked files to count the pages.

A choice of how it is printed or opened doesn't change what is packed. So the files are read once,
and again only when something about them changed. What is shown is always what a new count finds.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from random import Random
from threading import Event

import pytest

from ethernity.app.desk.printing.page_plan import BackupCount, backup_count_key, count_backup
from ethernity.app.desk.readiness import is_counting
from ethernity.app.desk.screens.backup import Backup
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES, MAX_DECOMPRESSED_PAYLOAD_BYTES
from ethernity.jobs.backup.request import BackupRequest
from tests.support.counting import CountedWork, Work, count_work, edit_in_place, on_the_ui
from tests.support.desk import on_the_desk
from tests.support.screens import Elsewhere, NewBackup, open_new_backup
from tests.support.waiting import wait_for_the_test

Change = Callable[[BackupRequest], object]
SIZE = 12_000
# Files that don't get smaller when they are packed, and one that nearly disappears.
NOISE, OTHER_NOISE = Random(1).randbytes(SIZE), Random(2).randbytes(SIZE)
ZEROS = bytes(SIZE)

LAYOUTS: dict[str, Change] = {
    "design": lambda state: setattr(state, "design", "ledger"),
    "paper": lambda state: setattr(state, "paper_size", "Letter"),
    "density": lambda state: setattr(state, "qr_chunk_size", 256),
    "sheets": lambda state: state.set_sheet_count(5),
    "needed": lambda state: state.set_needed(3),
    "words": lambda state: state.set_passphrase_words(12),
    "own passphrase": lambda state: state.set_own_passphrase("zulu marmalade 4471 zulu"),
}


class CountingDesk:
    """New backup on screen, counting as it does for a user."""

    def __init__(self, opened: NewBackup, work: CountedWork) -> None:
        self.opened, self.work = opened, work

    @property
    def state(self) -> BackupRequest:
        return self.opened.state

    @property
    def screen(self) -> Backup:
        (screen,) = [one for one in self.opened.host.screen_stack if isinstance(one, Backup)]
        return screen

    async def counted(self) -> BackupCount:
        """Wait until the pages are counted, and give what is shown then."""

        screen = self.screen
        await self.opened.desk.until(
            lambda: screen.count is not None and not is_counting(self.state, screen.count),
            "the count of the pages",
        )
        assert screen.count is not None
        return screen.count

    async def begin(self, change: Change) -> None:
        """Change the task, and let the screen find out what follows."""

        def change_and_show() -> None:
            change(self.state)
            self.screen.show_task()

        await on_the_ui(self.opened, change_and_show)

    async def after(self, change: Change) -> Work:
        """Change the task, and give the work that the next count takes. It has to be right."""

        self.work.take()
        before = backup_count_key(self.state)
        await self.begin(change)
        assert backup_count_key(self.state) != before, "The pages do not depend on this change"
        shown = await self.counted()
        work = self.work.take()
        self.is_what_a_new_count_finds(shown)
        return work

    def is_what_a_new_count_finds(self, shown: BackupCount) -> None:
        assert _found(shown) == _found(count_backup(self.state.model_copy(deep=True)))
        self.work.take()


def _found(count: BackupCount) -> tuple[object, ...]:
    return count.measure, count.plan, count.packed_bytes, count.problem, count.problem_paths


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    return count_work(monkeypatch)


@pytest.fixture
def papers(tmp_path: Path) -> Path:
    """A folder to back up, with two files."""

    folder = tmp_path / "papers"
    folder.mkdir()
    (folder / "a.bin").write_bytes(NOISE)
    (folder / "b.bin").write_bytes(OTHER_NOISE)
    return folder


@asynccontextmanager
async def counting(
    folder: Path, work: CountedWork, *marked: Path, change: Change = lambda _state: None
) -> AsyncIterator[CountingDesk]:
    """Open New backup and wait for its first count, which has to read and pack everything."""

    async with open_new_backup(folder, marked=marked, count=None) as opened:
        desk = CountingDesk(opened, work)
        await desk.counted()
        await desk.begin(change)
        shown = await desk.counted()
        first = work.take()
        assert sum(first.reads.values()) and first.packs, "The first count does all of the work"
        assert shown.plan is not None
        yield desk


# What is counted


@pytest.mark.parametrize("what", ["reads", "packs"])
@on_the_desk
async def test_how_it_is_printed_and_opened_takes_no_more_work(
    what: str, papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    done: dict[str, int] = {}
    async with counting(tmp_path, work, papers) as desk:
        for name, change in LAYOUTS.items():
            found = await desk.after(change)
            done[name] = found.packs if what == "packs" else sum(found.reads.values())
    assert done == dict.fromkeys(LAYOUTS, 0)


# What has to be done again


def _edit(folder: Path) -> None:
    edit_in_place(folder / "a.bin", ZEROS)


def _add(folder: Path) -> None:
    (folder / "c.bin").write_bytes(Random(3).randbytes(SIZE))


def _remove(folder: Path) -> None:
    (folder / "b.bin").unlink()


def _replace(folder: Path) -> None:
    """Put another file of the same name, size and time in its place."""

    file, other = folder / "a.bin", folder.parent / "other.bin"
    other.write_bytes(ZEROS)
    times = file.stat()
    os.utime(other, ns=(times.st_atime_ns, times.st_mtime_ns))
    other.replace(file)


# Windows keeps no time of the last change that a program can't put back.
_NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")


@pytest.mark.parametrize(
    ("change", "files"),
    [
        pytest.param(_edit, {"a.bin", "b.bin"}, id="edited", marks=_NOT_ON_WINDOWS),
        pytest.param(_add, {"a.bin", "b.bin", "c.bin"}, id="added"),
        pytest.param(_remove, {"a.bin"}, id="removed"),
        pytest.param(_replace, {"a.bin", "b.bin"}, id="replaced"),
    ],
)
@on_the_desk
async def test_changed_files_are_read_again(
    change: Callable[[Path], None],
    files: set[str],
    papers: Path,
    tmp_path: Path,
    work: CountedWork,
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        before = (await desk.counted()).packed_bytes
        change(papers)
        done = await desk.after(LAYOUTS["design"])
        assert done.reads == dict.fromkeys(files, 1)
        assert done.packs == 1
        assert (await desk.counted()).packed_bytes != before


@_NOT_ON_WINDOWS
@on_the_desk
async def test_a_file_that_is_marked_itself_is_read_again_after_an_edit(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers / "a.bin", papers / "b.bin") as desk:
        _edit(papers)
        done = await desk.after(LAYOUTS["paper"])
        assert done == Work({"a.bin": 1, "b.bin": 1}, packs=1)


@on_the_desk
async def test_other_marks_are_read_and_packed(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers / "a.bin") as desk:
        done = await desk.after(lambda state: state.mark(papers / "b.bin"))
        assert done == Work({"a.bin": 1, "b.bin": 1}, packs=1)
        done = await desk.after(lambda state: state.unmark(papers / "a.bin"))
        assert done == Work({"b.bin": 1}, packs=1)


@on_the_desk
async def test_another_folder_to_keep_paths_from_packs_other_names(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    deep = tmp_path / Random(4).randbytes(60).hex() / Random(5).randbytes(60).hex()
    deep.parent.mkdir()
    shutil.move(papers, deep)
    async with counting(tmp_path, work, deep / "a.bin", deep / "b.bin") as desk:
        before = (await desk.counted()).packed_bytes
        done = await desk.after(lambda state: state.set_base_dir(tmp_path))
        assert done == Work({"a.bin": 1, "b.bin": 1}, packs=1)
        assert (await desk.counted()).packed_bytes != before


def _settings_file(path: Path, codec: str) -> Path:
    usual = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    line = '\npayload_codec = "auto"'
    assert usual.count(line) == 1
    path.write_text(usual.replace(line, f'\npayload_codec = "{codec}"'), encoding="utf-8")
    return path


@pytest.mark.parametrize("same_file", [True, False])
@on_the_desk
async def test_settings_that_pack_another_way_are_noticed(
    same_file: bool, tmp_path: Path, work: CountedWork
) -> None:
    (tmp_path / "zeros.bin").write_bytes(ZEROS)
    settings = _settings_file(tmp_path / "settings.toml", "auto")
    async with counting(
        tmp_path,
        work,
        tmp_path / "zeros.bin",
        change=lambda state: setattr(state, "config_path", settings),
    ) as desk:
        before = (await desk.counted()).packed_bytes
        other = _settings_file(settings if same_file else tmp_path / "other.toml", "raw")

        def change(state: BackupRequest) -> None:
            state.config_path = other
            LAYOUTS["design"](state)

        done = await desk.after(change)
        assert done.packs == 1
        after = (await desk.counted()).packed_bytes
        assert before is not None and after is not None
        assert before < SIZE < after


@_NOT_ON_WINDOWS
@on_the_desk
async def test_a_file_that_changes_during_the_count_is_read_again_by_the_next(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        _add(papers)
        # The file was read as it was, and is another one before the count has ended.
        work.after_the_next_read(papers / "a.bin", lambda: _edit(papers))
        await desk.begin(LAYOUTS["design"])
        await desk.counted()
        done = await desk.after(LAYOUTS["paper"])
        assert done == Work({"a.bin": 1, "b.bin": 1, "c.bin": 1}, packs=1)


@on_the_desk
async def test_a_count_that_was_stopped_leaves_nothing_wrong(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    reading, go_on = Event(), Event()

    def hold() -> None:
        reading.set()
        wait_for_the_test(go_on, "the reading of a file")

    async with counting(tmp_path, work, papers) as desk:
        _add(papers)
        work.after_the_next_read(papers / "a.bin", hold)
        await desk.begin(LAYOUTS["design"])
        try:
            await desk.opened.desk.until(reading.is_set, "the reading of a file")
            _replace(papers)
            await desk.begin(LAYOUTS["paper"])
            await desk.counted()
        finally:
            go_on.set()
        await desk.opened.desk.until(
            lambda: all(worker.is_finished for worker in desk.opened.host.workers),
            "the end of the work",
        )
        await desk.after(LAYOUTS["density"])


@on_the_desk
async def test_files_that_change_on_another_screen_are_noticed_by_the_next_count(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        await desk.opened.go_to(Elsewhere())
        _replace(papers)
        await desk.opened.press("escape")
        await desk.opened.desk.until(
            lambda: desk.opened.host.screen is desk.screen, "New backup again"
        )
        done = await desk.after(LAYOUTS["design"])
        assert done.packs == 1


@on_the_desk
async def test_too_much_is_refused_before_any_file_is_read(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        with (papers / "video.bin").open("wb") as file:
            file.truncate(MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)
        for name in ("design", "paper"):
            assert await desk.after(LAYOUTS[name]) == Work()
            shown = await desk.counted()
            assert shown.plan is None and shown.problem is not None
        (papers / "video.bin").unlink()
        await desk.after(LAYOUTS["density"])
        assert (await desk.counted()).plan is not None


@on_the_desk
async def test_too_much_after_packing_says_so_with_every_design(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        (papers / "photo.bin").write_bytes(Random(6).randbytes(MAX_CIPHERTEXT_BYTES))
        over = []
        for name in ("design", "paper"):
            await desk.after(LAYOUTS[name])
            shown = await desk.counted()
            assert shown.plan is None and shown.problem is not None
            over.append(shown.over_by)
        assert over[0] is not None and over[0] == over[1]


@_NOT_ON_WINDOWS
@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads all files")
@on_the_desk
async def test_a_file_that_can_not_be_read_any_more_is_told(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as desk:
        (papers / "a.bin").chmod(0)
        try:
            await desk.after(LAYOUTS["design"])
            shown = await desk.counted()
            assert shown.plan is None and shown.problem is not None
        finally:
            (papers / "a.bin").chmod(0o600)


@on_the_desk
async def test_no_contents_of_a_file_are_held_after_a_count(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    during: list[int] = []
    work.after_the_next_read(papers / "b.bin", lambda: during.append(work.contents_held))
    async with counting(tmp_path, work, papers) as desk:
        await desk.after(LAYOUTS["design"])
        await desk.opened.desk.until(
            lambda: all(worker.is_finished for worker in desk.opened.host.workers),
            "the end of the work",
        )
        assert during and during[0], "While they are read they are found"
        assert work.contents_held == 0
