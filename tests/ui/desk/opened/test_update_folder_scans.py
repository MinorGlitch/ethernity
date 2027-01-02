"""How often the pages in the folder of an update are scanned, when several things look at them.

Add files looks at that folder by itself. The user can go on meanwhile, and what comes next needs
the same pages. The first look is held in the middle here, as one at many pages takes long.
"""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.add import AddPanel
from ethernity.extensions.staging import extension_output_directory_name
from tests.support.backups import small_backup, write_scans
from tests.support.counting import CountedScans, count_scans
from tests.support.opened_backup import OpenedBackup, open_backup
from tests.support.waiting import wait_for_the_test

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
def held(scans: CountedScans, folder: Path) -> HeldScan:
    return HeldScan(scans, folder)


@asynccontextmanager
async def adding(
    folder: Path, *added: Path, held: HeldScan | None = None
) -> AsyncIterator[OpenedBackup]:
    """Add files to the original, which sheets among its pages unlock."""

    small = small_backup(updates=1)
    pages = write_scans(folder / "will", page=small.original.signed, sheet=small.sheets()[:2])
    source = BackupSource("folder", (pages,))
    async with open_backup(folder, task="add_files", source=source, added=added) as opened:
        try:
            await opened.wait_to_see("signed, unlocked", "Did you ever print an update 01?")
            yield opened
        finally:
            if held is not None:
                held.let_go()


async def _look_is_held(opened: OpenedBackup, held: HeldScan) -> None:
    await opened.desk.until(held.begun.is_set, "the look at the folder")


# How often each page is scanned


async def test_loading_the_update_while_its_folder_is_looked_at(
    tmp_path: Path, held: HeldScan
) -> None:
    async with adding(tmp_path, held=held) as opened:
        await _look_is_held(opened, held)
        await opened.press("y")
        await opened.pick("Load the newer update", held.folder.name)
        await opened.wait_to_see("Did you ever print an update 02?")
        held.let_go()
        await opened.nothing_at_work()
    assert held.too_many == dict.fromkeys(held.pages, 0)


async def test_choosing_files_while_the_folder_is_looked_at(tmp_path: Path, held: HeldScan) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, held=held) as opened:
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


async def test_going_on_to_the_last_look_while_the_folder_is_looked_at(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt", held=held) as opened:
        await _look_is_held(opened, held)
        await opened.press("n")
        await opened.wait_to_see("Review pages  r")
        await opened.press("r")
        await opened.wait_to_see(IS_THERE, "Load it first  r")
        held.let_go()
        await opened.nothing_at_work()
    assert held.too_many == dict.fromkeys(held.pages, 0)


async def _visit_the_help(opened: OpenedBackup) -> None:
    await opened.press("question_mark")
    await opened.desk.until(lambda: opened.task is None, "the help")
    await opened.press("escape")
    await opened.back()


async def test_coming_back_during_the_look_scans_each_good_page_of_a_refused_folder_once(
    tmp_path: Path, held: HeldScan
) -> None:
    """One bad file refuses the folder. The second look tries it again, but not the good pages."""

    (held.folder / "torn.png").write_bytes(b"no picture")
    async with adding(tmp_path, held=held) as opened:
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


async def test_no_page_of_the_folder_is_scanned_when_it_can_not_be_loaded(
    tmp_path: Path, folder: Path, scans: CountedScans
) -> None:
    """Pages can't join a backup that was typed. That an update is there is told all the same."""

    keys = tmp_path / "keys.txt"
    keys.write_bytes(b"k" * 500)
    source = BackupSource("text", text=small_backup(updates=1).original.text)
    async with open_backup(tmp_path, task="add_files", source=source, added=[keys]) as opened:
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


async def test_reopening_the_same_backup_on_another_tab_discards_the_old_scan(
    tmp_path: Path, held: HeldScan
) -> None:
    async with adding(tmp_path, held=held) as opened:
        await _look_is_held(opened, held)
        await opened.go_to("1", "restore")
        await opened.open("will")
        await opened.wait_to_see("signed, unlocked")
        held.let_go()
        await opened.nothing_at_work()
        assert opened.screen.query_one(AddPanel).folder_check is None

        await opened.go_to("2", "add_files")
        await opened.nothing_at_work()
        assert held.counts == dict.fromkeys(held.pages, 2)


async def test_an_update_that_goes_away_during_the_look_is_not_offered(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt", held=held) as opened:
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


async def test_a_page_that_changes_during_the_look_is_scanned_again(
    tmp_path: Path, held: HeldScan
) -> None:
    (tmp_path / "keys.txt").write_bytes(b"k" * 500)
    async with adding(tmp_path, tmp_path / "keys.txt", held=held) as opened:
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
