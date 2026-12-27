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

from ethernity.app.desk.add_panel import AddPanel
from ethernity.formats.extension_mode import UpdateMode
from ethernity.tasks.add_files import (
    AddFilesTaskState,
    UpdateCount,
    count_update,
    measure_update,
    problem_words,
    update_count_key,
    update_documents,
    update_rows,
)
from ethernity.tasks.backup_snapshot import BackupSource
from tests.support.counted_scans import count_scans
from tests.support.counted_work import (
    CountedWork,
    Work,
    count_work,
    edit_in_place,
    on_the_ui,
)
from tests.support.desk_add import AddHost
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import OpenBackupDesk, open_backup
from tests.unit import small_backups
from tests.unit.small_backups import FILES, SmallBackup, small_backup, write_scans

Change = Callable[[AddFilesTaskState], object]
SIZE = 12_000
NOISE, OTHER_NOISE, ZEROS = Random(1).randbytes(SIZE), Random(2).randbytes(SIZE), bytes(SIZE)


def _make_sheets(state: AddFilesTaskState) -> None:
    state.create_recovery_sheets = True


LAYOUTS: Mapping[str, Change] = {
    "design": lambda state: setattr(state, "design", "ledger"),
    "paper": lambda state: setattr(state, "paper_size", "Letter"),
    "density": lambda state: setattr(state, "qr_chunk_size", 256),
    "sheets": _make_sheets,
}


class CountingDesk:
    """An opened backup with Add files in front, counting as it does for a user."""

    def __init__(self, opened: OpenBackupDesk, work: CountedWork) -> None:
        self.opened, self.work = opened, work

    @property
    def state(self) -> AddFilesTaskState:
        return self.opened.tasks.add_files

    @property
    def panel(self) -> AddPanel:
        return self.opened.screen.query_one(AddPanel)

    async def counted(self) -> None:
        await self.opened.nothing_at_work()
        await self.opened.desk.until(
            lambda: not any(row.counting for row in self.panel.documents), "the count of the pages"
        )

    async def after(self, change: Change, *, check: bool = True) -> Work:
        """Change the task, and give the work that the next count takes. It has to be right.

        ``check`` compares it with a new count, which derives a key.
        """

        self.work.take()

        def change_and_show() -> None:
            before = update_count_key(self.state)
            change(self.state)
            assert update_count_key(self.state) != before, "The pages do not depend on this change"
            self.panel.show_task()

        await on_the_ui(self.opened, change_and_show)
        await self.counted()
        work = self.work.take()
        if check:
            self.is_what_a_new_count_finds()
        return work

    def new_count(self) -> UpdateCount:
        """Count from the start, with nothing that was kept of an earlier count."""

        snapshot = self.opened.host.opened_backup.snapshot
        assert snapshot is not None
        state = self.state.model_copy()
        found = count_update(state, snapshot, measure_update(state))
        self.work.take()
        return found

    def is_what_a_new_count_finds(self) -> UpdateCount:
        snapshot = self.opened.host.opened_backup.snapshot
        assert snapshot is not None
        found = self.new_count()
        plan = found.plan or update_documents(self.state)
        assert self.panel.documents == update_rows(plan, snapshot, counting=False)
        assert self.panel.rows == found.rows
        told = "" if found.problem is None else problem_words(found.problem.code)[1]
        assert self.panel.trouble == ("" if found.problem_paths else told)
        return found

    @property
    def update_pages(self) -> int | None:
        return next(row.pages for row in self.panel.documents if row.kind == "backup")


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    count_scans(monkeypatch)
    return count_work(monkeypatch)


@pytest.fixture
def grown(monkeypatch: pytest.MonkeyPatch) -> SmallBackup:
    """A backup of a few bytes, and an update that takes many more pages."""

    with monkeypatch.context() as patch:
        patch.setattr(small_backups, "UPDATES", ({"photos/a.jpg": NOISE},))
        patch.setattr(small_backups, "_ONE_CODE", 1_200)
        # Not the one that remembers what it made: other tests get the usual backup from that.
        return small_backup.__wrapped__(updates=1)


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
    async with open_backup(folder, task="add_files", source=source, host=AddHost(added)) as opened:
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update")
        await opened.press("n")
        await opened.wait_to_see("You said")
        desk = CountingDesk(opened, work)
        await desk.counted()
        first = work.take()
        assert sum(first.reads.values()) and first.keys, "The first count does all of the work"
        assert desk.is_what_a_new_count_finds().plan is not None
        yield desk


# What is counted


@pytest.mark.parametrize("what", ["reads", "keys"])
@on_the_desk
async def test_how_it_is_printed_takes_no_more_work(
    what: str, new: Path, tmp_path: Path, work: CountedWork
) -> None:
    done: dict[str, int] = {}
    async with adding(tmp_path, work, new / "a.bin") as desk:
        for name, change in LAYOUTS.items():
            found = await desk.after(change, check=what == "keys")
            done[name] = found.keys if what == "keys" else sum(found.reads.values())
    assert done == dict.fromkeys(LAYOUTS, 0)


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
@on_the_desk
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
        done = await desk.after(LAYOUTS["paper"])
        assert done.reads == dict.fromkeys(files, 1)
        with_new_files = desk.update_pages
        assert with_new_files is not None and with_new_files != before


@_NOT_ON_WINDOWS
@on_the_desk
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
        desk.is_what_a_new_count_finds()
        assert desk.update_pages != before


@on_the_desk
async def test_a_backup_that_can_not_be_unlocked_any_more_is_told(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    def change(state: AddFilesTaskState) -> None:
        state.passphrase = "another one 4471"
        LAYOUTS["design"](state)

    async with adding(tmp_path, work, new / "a.bin") as desk:
        await desk.after(change)
        assert desk.is_what_a_new_count_finds().problem is not None
        assert desk.update_pages is None


@on_the_desk
async def test_the_other_way_to_update_is_counted(
    new: Path, tmp_path: Path, work: CountedWork, grown: SmallBackup
) -> None:
    async with adding(tmp_path, work, new / "b.bin", backup=grown) as desk:
        pages = {}
        for mode in (UpdateMode.INCREMENTAL, UpdateMode.CUMULATIVE):
            await desk.after(lambda state, mode=mode: setattr(state, "update_mode", mode))
            pages[mode] = desk.update_pages
        assert pages[UpdateMode.INCREMENTAL] != pages[UpdateMode.CUMULATIVE]


@on_the_desk
async def test_another_folder_to_keep_paths_from_is_counted(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    (tmp_path / "elsewhere").mkdir()

    def keep_from(folder: Path) -> Change:
        def change(state: AddFilesTaskState) -> None:
            state.base_dir = folder
            LAYOUTS["design"](state)

        return change

    async with adding(tmp_path, work, new / "a.bin") as desk:
        done = await desk.after(keep_from(tmp_path))
        assert done == Work({"a.bin": 1}, packs=done.packs, keys=1)
        assert desk.update_pages is not None
        # The file is not in this one, so it can't have a name.
        await desk.after(keep_from(tmp_path / "elsewhere"))
        assert desk.update_pages is None and desk.panel.trouble


@on_the_desk
async def test_a_folder_that_became_the_one_of_the_backup_is_noticed(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new) as desk:
        # With half of the files of the backup, the names start inside the folder.
        (new / "legal").mkdir()
        for name in ("legal/will.txt", "legal/deed.txt"):
            (new / name).write_bytes(FILES[name])
        await desk.after(LAYOUTS["design"])


@on_the_desk
async def test_an_answer_that_does_not_fit_the_backup_is_told(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    def expect(state: AddFilesTaskState) -> None:
        state.expected_head_doc_hash, state.allow_stale_head = "ab" * 32, False
        LAYOUTS["design"](state)

    def allow(state: AddFilesTaskState) -> None:
        state.expected_head_doc_hash, state.allow_stale_head = None, True
        LAYOUTS["paper"](state)

    async with adding(tmp_path, work, new / "a.bin") as desk:
        await desk.after(expect)
        assert desk.is_what_a_new_count_finds().problem is not None
        await desk.after(allow)
        assert desk.is_what_a_new_count_finds().plan is not None


@on_the_desk
async def test_no_contents_of_the_new_files_are_held_after_a_count(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    during: list[int] = []
    work.after_the_next_read(new / "a.bin", lambda: during.append(work.contents_held))
    async with adding(tmp_path, work, new / "a.bin") as desk:
        await desk.after(LAYOUTS["design"])
        assert during and during[0], "While they are read they are found"
        assert work.contents_held == 0
