"""How often Add files reads the new files and derives a key to count the pages of the update.

A choice of how the update is printed doesn't change what is in it. Whatever does change it, or
whether it can be made at all, is found out again. What is shown is always what a new count finds.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from random import Random

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.add import AddPanel
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    count_update,
    measure_update,
    problem_words,
    update_count_key,
    update_documents,
    update_rows,
)
from ethernity.app.desk.printing.page_plan import DocumentRow
from ethernity.app.desk.widgets.controls import DocumentList
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from tests.support.backups import FILES, SmallBackup, backup_with_update, small_backup, write_scans
from tests.support.counting import (
    CountedWork,
    Work,
    count_scans,
    count_work,
    edit_in_place,
    on_the_ui,
)
from tests.support.opened_backup import OpenedBackup, open_backup

Change = Callable[[AddFilesRequest], object]
SIZE = 12_000
NOISE, OTHER_NOISE, ZEROS = Random(1).randbytes(SIZE), Random(2).randbytes(SIZE), bytes(SIZE)


def _make_sheets(state: AddFilesRequest) -> None:
    state.create_recovery_sheets = True


LAYOUTS: Mapping[str, Change] = {
    "design": lambda state: setattr(state, "design", "ledger"),
    "paper": lambda state: setattr(state, "paper_size", "Letter"),
    "density": lambda state: setattr(state, "qr_chunk_size", 256),
    "sheets": _make_sheets,
}


class CountingDesk:
    """An opened backup with Add files in front, counting as it does for a user."""

    def __init__(self, opened: OpenedBackup, work: CountedWork) -> None:
        self.opened, self.work = opened, work

    @property
    def state(self) -> AddFilesRequest:
        return self.opened.tasks.add_files

    @property
    def panel(self) -> AddPanel:
        return self.opened.screen.query_one(AddPanel)

    @property
    def documents(self) -> tuple[DocumentRow, ...]:
        return self.panel.query_one(DocumentList).documents

    async def counted(self) -> None:
        await self.opened.nothing_at_work()
        await self.opened.desk.until(
            lambda: not any(row.counting for row in self.documents), "the count of the pages"
        )

    async def after(self, change: Change) -> tuple[Work, UpdateCount]:
        """Measure the incremental work before comparing with a fresh count."""

        self.work.take()

        def change_and_show() -> None:
            with self.panel.edit() as state:
                before = update_count_key(state)
                change(state)
                assert update_count_key(state) != before, "The pages do not depend on this change"

        await on_the_ui(self.opened, change_and_show)
        await self.counted()
        work = self.work.take()
        return work, self.assert_matches_fresh_count()

    def assert_matches_fresh_count(self) -> UpdateCount:
        snapshot = self.opened.host.opened_backup.snapshot
        assert snapshot is not None
        state = self.state.model_copy()
        found = count_update(state, snapshot, measure_update(state))
        self.work.take()
        plan = found.plan or update_documents(self.state)
        assert self.documents == update_rows(plan, snapshot, counting=False)
        assert self.panel.rows == found.rows
        told = "" if found.problem is None else problem_words(found.problem.code)[1]
        assert self.panel.trouble == ("" if found.problem_paths else told)
        return found

    @property
    def update_pages(self) -> int | None:
        return next(row.pages for row in self.documents if row.kind == "backup")


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    count_scans(monkeypatch)
    return count_work(monkeypatch)


@pytest.fixture
def grown() -> SmallBackup:
    """A backup of a few bytes, and an update that takes many more pages."""

    return backup_with_update({"photos/a.jpg": NOISE}, one_code=1_200)


@pytest.fixture
def new(tmp_path: Path) -> Path:
    """A folder with two files that the backup doesn't have."""

    folder = tmp_path / "new"
    folder.mkdir()
    (folder / "a.bin").write_bytes(NOISE)
    (folder / "b.bin").write_bytes(OTHER_NOISE)
    return folder


@asynccontextmanager
async def adding(
    folder: Path, work: CountedWork, *added: Path, backup: SmallBackup | None = None
) -> AsyncIterator[CountingDesk]:
    """Open a backup that sheets among its pages unlock, add files and wait for the first count."""

    backup = backup or small_backup()
    write_scans(folder / "will", page=backup.signed, sheet=backup.sheets()[:2])
    source = BackupSource("folder", (folder / "will",))
    async with open_backup(folder, task="add_files", source=source, added=added) as opened:
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update")
        await opened.press("n")
        await opened.wait_to_see("You said")
        desk = CountingDesk(opened, work)
        await desk.counted()
        first = work.take()
        assert sum(first.reads.values()) and first.keys, "The first count does all of the work"
        assert desk.update_pages is not None
        yield desk


# What is counted


async def test_how_it_is_printed_takes_no_more_work(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new / "a.bin") as desk:
        assert desk.assert_matches_fresh_count().plan is not None
        for name, change in LAYOUTS.items():
            found, _ = await desk.after(change)
            assert not sum(found.reads.values()), name
            assert found.keys == 0, name


# What has to be done again

# Windows keeps no time of the last change that a program can't put back.
_NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")


def _edit(folder: Path) -> None:
    edit_in_place(folder / "a.bin", ZEROS)


def _add(folder: Path) -> None:
    (folder / "c.bin").write_bytes(Random(3).randbytes(SIZE))


def _remove(folder: Path) -> None:
    (folder / "b.bin").unlink()


@pytest.mark.parametrize(
    ("change", "files"),
    [
        pytest.param(_edit, {"a.bin", "b.bin"}, id="edited", marks=_NOT_ON_WINDOWS),
        pytest.param(_add, {"a.bin", "b.bin", "c.bin"}, id="added"),
        pytest.param(_remove, {"a.bin"}, id="removed"),
    ],
)
async def test_changed_files_are_read_again(
    change: Callable[[Path], None],
    files: set[str],
    new: Path,
    tmp_path: Path,
    work: CountedWork,
) -> None:
    async with adding(tmp_path, work, new) as desk:
        before = desk.update_pages
        change(new)
        done, _ = await desk.after(LAYOUTS["paper"])
        assert done.reads == dict.fromkeys(files, 1)
        with_new_files = desk.update_pages
        assert with_new_files is not None and with_new_files != before


@_NOT_ON_WINDOWS
async def test_coming_back_from_another_screen_looks_at_the_files_again(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new / "a.bin") as desk:
        before = desk.update_pages
        await desk.opened.press("question_mark")
        await desk.opened.desk.until(lambda: desk.opened.task is None, "the help")
        _edit(new)
        await desk.opened.press("escape")
        await desk.opened.back()
        await desk.counted()
        assert work.take().reads == {"a.bin": 1}
        desk.assert_matches_fresh_count()
        assert desk.update_pages != before


async def test_a_backup_that_can_not_be_unlocked_any_more_is_told(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new / "a.bin") as desk:
        # The original reading succeeded, but the next count can no longer unlock it.
        (tmp_path / "will" / "sheet-2.png").unlink()
        _, count = await desk.after(LAYOUTS["design"])
        assert count.problem is not None
        assert desk.update_pages is None


async def test_the_other_way_to_update_is_counted(
    new: Path, tmp_path: Path, work: CountedWork, grown: SmallBackup
) -> None:
    async with adding(tmp_path, work, new / "b.bin", backup=grown) as desk:
        pages = {}
        for mode in (UpdateMode.INCREMENTAL, UpdateMode.CUMULATIVE):
            await desk.after(lambda state, mode=mode: setattr(state, "update_mode", mode))
            pages[mode] = desk.update_pages
        assert pages[UpdateMode.INCREMENTAL] != pages[UpdateMode.CUMULATIVE]


async def test_another_folder_to_keep_paths_from_is_counted(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    (tmp_path / "elsewhere").mkdir()

    def keep_from(folder: Path) -> Change:
        def change(state: AddFilesRequest) -> None:
            state.base_dir = folder
            LAYOUTS["design"](state)

        return change

    async with adding(tmp_path, work, new / "a.bin") as desk:
        done, _ = await desk.after(keep_from(tmp_path))
        assert done == Work({"a.bin": 1}, packs=done.packs, keys=1)
        assert desk.update_pages is not None
        # The file is not in this one, so it can't have a name.
        await desk.after(keep_from(tmp_path / "elsewhere"))
        assert desk.update_pages is None and desk.panel.trouble


async def test_a_folder_that_became_the_one_of_the_backup_is_noticed(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new) as desk:
        # With half of the files of the backup, the names start inside the folder.
        (new / "legal").mkdir()
        for name in ("legal/will.txt", "legal/deed.txt"):
            (new / name).write_bytes(FILES[name])
        await desk.after(LAYOUTS["design"])


async def test_an_answer_that_does_not_fit_the_backup_is_told(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    def expect(state: AddFilesRequest) -> None:
        state.expected_head_doc_hash, state.allow_stale_head = "ab" * 32, False
        LAYOUTS["design"](state)

    def allow(state: AddFilesRequest) -> None:
        state.expected_head_doc_hash, state.allow_stale_head = None, True
        LAYOUTS["paper"](state)

    async with adding(tmp_path, work, new / "a.bin") as desk:
        _, count = await desk.after(expect)
        assert count.problem is not None
        _, count = await desk.after(allow)
        assert count.plan is not None


async def test_no_contents_of_the_new_files_are_held_after_a_count(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    during: list[int] = []
    work.after_the_next_read(new / "a.bin", lambda: during.append(work.contents_held))
    async with adding(tmp_path, work, new / "a.bin") as desk:
        await desk.after(LAYOUTS["design"])
        assert during and during[0], "While they are read they are found"
        assert work.contents_held == 0
