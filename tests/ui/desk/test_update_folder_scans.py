"""How often the pages in the folder of an update are scanned, when several things look at them.

Add files looks at that folder by itself. The user can go on meanwhile, and what comes next needs
the same pages. The first look is held in the middle here, as one at many pages takes long.
"""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event

import pytest

from ethernity.extensions.staging import extension_output_directory_name
from ethernity.tasks.backup_snapshot import BackupSource
from tests.support.counted_scans import CountedScans, count_scans
from tests.support.desk import wait_for_the_test
from tests.support.desk_add import AddHost
from tests.support.desk_backup import on_the_desk
from tests.support.desk_open import OpenBackupDesk, open_backup
from tests.unit.small_backups import small_backup, write_scans

IS_THERE = "Update 01 is already here"


class HeldScan:
    """The first look at the folder, which stays in the middle until the test lets it go on."""

    def __init__(self, scans: CountedScans, folder: Path) -> None:
        self.folder, self.scans = folder, scans
        self.pages = sorted(path.name for path in folder.iterdir())
        self.at = self.pages[1]
        self.begun, self._go_on = Event(), Event()
        scans.after_the_next(folder / self.at, self._hold)

    def _hold(self) -> None:
        self.begun.set()
        wait_for_the_test(self._go_on, "the look at the folder")

    def let_go(self) -> None:
        self._go_on.set()

    @property
    def counts(self) -> dict[str, int]:
        """How often each page of the update was scanned."""

        return {name: self.scans.counts.get(name, 0) for name in self.pages}

    @property
    def too_many(self) -> dict[str, int]:
        """The scans of each page beyond the one that it needs.

        The page that is held was not read to its end when somebody else needed it. So a second
        scan of that one is no waste that a kept scan can save.
        """

        needed = {name: 2 if name == self.at else 1 for name in self.pages}
        return {name: max(0, n - needed[name]) for name, n in self.counts.items()}


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """The folder that the first update of the backup is saved in, with that update in it."""

    small = small_backup(updates=1)
    name = extension_output_directory_name(small.original.doc_hash, 1)
    folder = write_scans(tmp_path / name, new=small.updates[0].signed)
    assert len(list(folder.iterdir())) >= 4
    return folder


@pytest.fixture
def held(scans: CountedScans, folder: Path) -> Iterator[HeldScan]:
    look = HeldScan(scans, folder)
    yield look
    look.let_go()


@asynccontextmanager
async def adding(folder: Path, *added: Path) -> AsyncIterator[OpenBackupDesk]:
    """Add files to the original, which sheets among its pages unlock."""

    small = small_backup(updates=1)
    pages = write_scans(folder / "will", page=small.original.signed, sheet=small.sheets()[:2])
    source = BackupSource("folder", (pages,))
    host = AddHost(added)
    async with open_backup(folder, task="add_files", source=source, host=host) as opened:
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update 01?")
        yield opened


async def _look_is_held(opened: OpenBackupDesk, held: HeldScan) -> None:
    await opened.desk.until(held.begun.is_set, "the look at the folder")


# How often each page is scanned


@on_the_desk
async def test_loading_the_update_while_its_folder_is_looked_at(
    tmp_path: Path, held: HeldScan
) -> None:
    async with adding(tmp_path) as opened:
        await _look_is_held(opened, held)
        await opened.press("y")
        await opened.pick("Load the newer update", held.folder.name)
        await opened.wait_to_see("Did you ever print an update 02?")
        held.let_go()
        await opened.nothing_at_work()
    assert held.too_many == dict.fromkeys(held.pages, 0)


@on_the_desk
async def test_choosing_files_while_the_folder_is_looked_at(tmp_path: Path, held: HeldScan) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path) as opened:
        await _look_is_held(opened, held)
        await opened.press("r")
        await opened.pick("Add to the backup", "keys.txt")
        await opened.desk.until(
            lambda: bool(opened.tasks.add_files.new_files), "the file that was chosen"
        )
        held.let_go()
        await opened.wait_to_see(IS_THERE, "Load it first  r")
        await opened.press("r")
        await opened.wait_to_see("Did you ever print an update 02?")
        await opened.nothing_at_work()
    # Nothing but the one look wanted these pages, so not even the held one is scanned twice.
    assert held.counts == dict.fromkeys(held.pages, 1)


@on_the_desk
async def test_going_on_to_the_last_look_while_the_folder_is_looked_at(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt") as opened:
        await _look_is_held(opened, held)
        await opened.press("n")
        await opened.wait_to_see("Review pages  r")
        await opened.press("r")
        await opened.wait_to_see(IS_THERE, "Load it first  r")
        held.let_go()
        await opened.nothing_at_work()
    assert held.too_many == dict.fromkeys(held.pages, 0)


async def _visit_the_help(opened: OpenBackupDesk) -> None:
    await opened.press("question_mark")
    await opened.desk.until(lambda: opened.task is None, "the help")
    await opened.press("escape")
    await opened.back()


@on_the_desk
async def test_coming_back_during_the_look_scans_each_good_page_of_a_refused_folder_once(
    tmp_path: Path, held: HeldScan
) -> None:
    """One bad file refuses the folder. The second look tries it again, but not the good pages."""

    (held.folder / "torn.png").write_bytes(b"no picture")
    async with adding(tmp_path) as opened:
        await _look_is_held(opened, held)
        await _visit_the_help(opened)
        held.let_go()
        await opened.nothing_at_work()
        assert held.counts == dict.fromkeys(held.pages, 1)
        assert held.scans.counts["torn.png"] == 2
        # Nobody can load them, so none of them is kept after that.
        await _visit_the_help(opened)
        await opened.nothing_at_work()
        assert held.counts == dict.fromkeys(held.pages, 2)


@on_the_desk
async def test_no_page_of_the_folder_is_scanned_when_it_can_not_be_loaded(
    tmp_path: Path, folder: Path, scans: CountedScans
) -> None:
    """Pages can't join a backup that was typed. That an update is there is told all the same."""

    keys = tmp_path / "keys.txt"
    keys.write_bytes(b"k" * 500)
    source = BackupSource("text", text=small_backup(updates=1).original.text)
    host = AddHost([keys])
    async with open_backup(tmp_path, task="add_files", source=source, host=host) as opened:
        await opened.wait_to_see("signed, locked")
        await opened.type_passphrase()
        await opened.wait_to_see("Did you ever print an update 01?", IS_THERE)
        await _visit_the_help(opened)
        await opened.wait_to_see(IS_THERE)
        await opened.nothing_at_work()
        assert not opened.sees("Load it first")
    assert folder.is_dir()
    assert scans.counts == {}


# What has to be looked at again


@on_the_desk
async def test_an_update_that_goes_away_during_the_look_is_not_offered(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt") as opened:
        await _look_is_held(opened, held)
        await opened.press("n")
        await opened.press("question_mark")
        await opened.desk.until(lambda: opened.task is None, "the help")
        shutil.move(held.folder, tmp_path / "gone")
        await opened.press("escape")
        await opened.back()
        held.let_go()
        await opened.wait_to_see("Review pages  r")
        await opened.nothing_at_work()
        assert not opened.sees(IS_THERE)


@on_the_desk
async def test_a_page_that_changes_during_the_look_is_scanned_again(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt") as opened:
        await _look_is_held(opened, held)
        await opened.press("question_mark")
        await opened.desk.until(lambda: opened.task is None, "the help")
        # It is no picture any more, so the folder can't be loaded.
        (held.folder / held.pages[0]).write_bytes(b"no picture")
        await opened.press("escape")
        await opened.back()
        held.let_go()
        await opened.wait_to_see(IS_THERE)
        await opened.nothing_at_work()
        assert held.counts[held.pages[0]] >= 2
        assert not opened.sees("Load it first")


@on_the_desk
async def test_an_update_that_came_while_the_user_was_away_is_found(
    tmp_path: Path, folder: Path, scans: CountedScans
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    away = tmp_path / "away"
    shutil.move(folder, away)
    async with adding(tmp_path, tmp_path / "keys.txt") as opened:
        await opened.nothing_at_work()
        assert not opened.sees(IS_THERE)
        await opened.press("question_mark")
        await opened.desk.until(lambda: opened.task is None, "the help")
        shutil.move(away, folder)
        await opened.press("escape")
        await opened.back()
        await opened.wait_to_see(IS_THERE, "Load it first  r")
        assert set(scans.counts) >= {path.name for path in folder.iterdir()}
