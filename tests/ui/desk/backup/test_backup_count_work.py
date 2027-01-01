"""How often New backup reads and packs the marked files to count the pages.

A choice of how it is printed or opened doesn't change what is packed. So the files are read once,
and again only when something about them changed. The final count must ignore stale results.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from random import Random
from threading import Event

import pytest

from ethernity.app.desk.printing.page_plan import BackupCount, count_backup
from ethernity.app.desk.readiness import is_counting
from ethernity.app.desk.screens.backup import Backup
from tests.support.counting import CountedWork, Work, count_work
from tests.support.screens import Elsewhere, NewBackup, open_new_backup
from tests.support.waiting import wait_for_the_test

SIZE = 12_000
# Files that don't get smaller when they are packed, and one that nearly disappears.
NOISE, OTHER_NOISE = Random(1).randbytes(SIZE), Random(2).randbytes(SIZE)
ZEROS = bytes(SIZE)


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
async def counting(folder: Path, work: CountedWork, papers: Path) -> AsyncIterator[NewBackup]:
    """Open New backup and wait for its first count, which has to read and pack everything."""

    async with open_new_backup(folder, marked=(papers,), count=None) as opened:
        shown = await counted(opened)
        first = work.take()
        assert sum(first.reads.values()) and first.packs, "The first count does all of the work"
        assert shown.plan is not None
        yield opened


async def counted(opened: NewBackup) -> BackupCount:
    screen = opened.host.screen
    assert isinstance(screen, Backup)
    await opened.desk.until(
        lambda: screen.count is not None and not is_counting(opened.state, screen.count),
        "the count of the pages",
    )
    assert screen.count is not None
    return screen.count


async def change_design(opened: NewBackup) -> None:
    before = opened.state.design
    await opened.press("shift+tab", "shift+tab", "right")
    await opened.desk.until(lambda: opened.state.design != before, "a different design")


def _replace(folder: Path) -> None:
    """Put another file of the same name, size and time in its place."""

    file, other = folder / "a.bin", folder.parent / "other.bin"
    other.write_bytes(ZEROS)
    times = file.stat()
    os.utime(other, ns=(times.st_atime_ns, times.st_mtime_ns))
    other.replace(file)


async def test_a_count_that_was_stopped_leaves_nothing_wrong(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    reading, go_on = Event(), Event()

    def hold() -> None:
        reading.set()
        wait_for_the_test(go_on, "the reading of a file")

    async with counting(tmp_path, work, papers) as opened:
        (papers / "c.bin").write_bytes(Random(3).randbytes(SIZE))
        work.after_the_next_read(papers / "a.bin", hold)
        try:
            await change_design(opened)
            await opened.desk.until(reading.is_set, "the reading of a file")
            _replace(papers)
            paper = opened.state.paper_size
            await opened.press("s")
            assert opened.state.paper_size != paper
            await counted(opened)
        finally:
            go_on.set()
        await opened.wait_for_counts_at_work(0)
        design = opened.state.design
        await opened.press("left")
        assert opened.state.design != design
        assert await counted(opened) == count_backup(opened.state.model_copy(deep=True))


async def test_files_that_change_on_another_screen_are_noticed_by_the_next_count(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with counting(tmp_path, work, papers) as opened:
        before = (await counted(opened)).packed_bytes
        await opened.desk.show(Elsewhere())
        _replace(papers)
        await opened.press("escape")
        await opened.desk.until(lambda: isinstance(opened.host.screen, Backup), "New backup again")
        await change_design(opened)
        assert (await counted(opened)).packed_bytes != before
        assert work.take() == Work({"a.bin": 1, "b.bin": 1}, packs=1)


async def test_changing_design_neither_rereads_nor_keeps_file_contents(
    papers: Path, tmp_path: Path, work: CountedWork
) -> None:
    during: list[int] = []
    work.after_the_next_read(papers / "b.bin", lambda: during.append(work.contents_held))
    async with counting(tmp_path, work, papers) as opened:
        await change_design(opened)
        assert (await counted(opened)).plan is not None
        await opened.wait_for_counts_at_work(0)
        assert work.take() == Work()
        assert during and during[0], "While they are read they are found"
        assert work.contents_held == 0
