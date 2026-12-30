"""How often Rebuild packs the old backup and looks at its pages again to count the new ones.

What is packed is the newest version. That one never changes, so its size is found out once. Any
other backup and a newer version have a size of their own.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Hashable, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from random import Random
from typing import Any

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels import rebuild as rebuild_panel
from ethernity.app.desk.panels.rebuild import RebuildPanel
from ethernity.app.desk.panels.rebuild_facts import (
    RebuildCount,
    RebuiltContents,
    count_rebuild,
    documents_to_rebuild,
    read_contents,
    rebuild_count_key,
    rebuild_preview,
    rebuild_to_run,
    sheets_to_make,
)
from ethernity.app.desk.printing.page_plan import DocumentRow
from ethernity.app.desk.widgets.controls import DocumentList
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.recovery import source_assessment
from tests.support.backups import SmallBackup, backup_with_update, small_backup, write_scans
from tests.support.counting import CountedWork, count_scans, count_work, on_the_ui, still_there
from tests.support.desk import on_the_desk
from tests.support.opened_backup import OpenedBackup, open_backup

Change = Callable[[RebuildRequest], object]

LAYOUTS: dict[str, Change] = {
    "design": lambda state: setattr(state, "design", "ledger"),
    "paper": lambda state: setattr(state, "paper_size", "Letter"),
    "density": lambda state: setattr(state, "qr_chunk_size", 256),
}


class CountingDesk:
    """An opened backup with Rebuild in front, counting as it does for a user."""

    def __init__(self, opened: OpenedBackup, work: CountedWork) -> None:
        self.opened, self.work = opened, work

    @property
    def state(self) -> RebuildRequest:
        return self.opened.tasks.rebuild

    @property
    def panel(self) -> RebuildPanel:
        return self.opened.screen.query_one(RebuildPanel)

    @property
    def _key(self) -> Hashable:
        snapshot = self.opened.host.opened_backup.snapshot
        assert snapshot is not None
        return rebuild_count_key(self.state, snapshot, self.opened.tasks.settings)

    @property
    def documents(self) -> tuple[DocumentRow, ...]:
        return self.panel.query_one(DocumentList).documents

    async def counted(self) -> tuple[DocumentRow, ...]:
        """Wait until the pages are counted, and give the rows that are shown then."""

        await self.opened.nothing_at_work()
        await self.opened.desk.until(
            lambda: not any(row.counting for row in self.documents), "the count of the pages"
        )
        return self.documents

    async def show(self, change: Change | None = None) -> None:
        """Change the task, let the panel find out what follows, and wait for it."""

        def change_and_show() -> None:
            before = self._key
            if change is not None:
                change(self.state)
                assert self._key != before, "The pages do not depend on this change"
            self.panel.show_task()

        await on_the_ui(self.opened, change_and_show)
        await self.counted()

    def is_what_a_new_count_finds(self, *, read: Callable[[Any], Any] = read_contents) -> None:
        snapshot = self.opened.host.opened_backup.snapshot
        assert snapshot is not None
        run = rebuild_to_run(self.state, self.opened.screen.folder)
        try:
            count = count_rebuild(run, snapshot, read(run))
        except (OSError, RuntimeError, ValueError):
            count = RebuildCount()
        plan = count.plan or documents_to_rebuild(self.state)
        rows, _ = rebuild_preview(plan, sheets_to_make(snapshot), counting=False)
        assert self.documents == rows
        self.work.take()

    @property
    def backup_pages(self) -> int | None:
        return next(row.pages for row in self.documents if row.kind == "backup")


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    count_scans(monkeypatch)
    return count_work(monkeypatch)


@pytest.fixture
def grown() -> SmallBackup:
    """A backup of a few bytes, and an update that takes many more pages."""

    return backup_with_update({"photos/a.jpg": Random(1).randbytes(12_000)}, one_code=1_200)


def _written(folder: Path, backup: SmallBackup, *, updates: int = 0) -> BackupSource:
    """Write the pages up to a version, with sheets among them that unlock it."""

    pages = [frame for document in backup.documents[: updates + 1] for frame in document.signed]
    write_scans(folder, page=pages, sheet=backup.sheets()[:2])
    return BackupSource("folder", (folder,))


@asynccontextmanager
async def rebuilding(
    folder: Path, source: BackupSource, work: CountedWork
) -> AsyncIterator[CountingDesk]:
    """Open a backup that sheets among its pages unlock, and wait for the first count."""

    async with open_backup(folder, task="rebuild", source=source) as opened:
        await opened.wait_to_see("signed, unlocked")
        desk = CountingDesk(opened, work)
        await desk.counted()
        assert work.take().packs, "The first count packs the backup"
        yield desk


# What is counted


@on_the_desk
async def test_how_it_is_printed_packs_nothing_again(tmp_path: Path, work: CountedWork) -> None:
    packs: dict[str, int] = {}
    async with rebuilding(tmp_path, _written(tmp_path / "will", small_backup()), work) as desk:
        for name, change in LAYOUTS.items():
            await desk.show(change)
            packs[name] = work.take().packs
            desk.is_what_a_new_count_finds()
    assert packs == dict.fromkeys(LAYOUTS, 0)


@on_the_desk
async def test_how_it_is_printed_does_not_look_for_sheets_again(
    tmp_path: Path, work: CountedWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[None] = []
    look = source_assessment.source_files_version

    def noted(paths: Iterable[str | Path | None]) -> str:
        looks.append(None)
        return look(paths)

    monkeypatch.setattr(source_assessment, "source_files_version", noted)
    walks: dict[str, int] = {}
    async with rebuilding(tmp_path, _written(tmp_path / "will", small_backup()), work) as desk:
        for name, change in LAYOUTS.items():
            looks.clear()
            await desk.show(change)
            walks[name] = len(looks)
        looks.clear()
        rebuild_to_run(desk.state, tmp_path)
        assert looks, "What is run still looks at the pages, and that is counted here"
    assert walks == dict.fromkeys(LAYOUTS, 0)


# What has to be done again


@on_the_desk
async def test_a_newer_version_is_packed(
    tmp_path: Path, work: CountedWork, grown: SmallBackup
) -> None:
    source = _written(tmp_path / "will", grown)
    later = write_scans(tmp_path / "later", page=grown.updates[0].signed)
    async with rebuilding(tmp_path, source, work) as desk:
        before = desk.backup_pages
        await desk.opened.wait_to_see("Did you ever print an update 01?")
        await desk.opened.press("y")
        await desk.opened.pick("Load the newer update", later.name)
        await desk.opened.wait_to_see("Did you ever print an update 02?")
        await desk.counted()
        assert work.take().packs == 1
        desk.is_what_a_new_count_finds()
        assert before is not None and desk.backup_pages is not None
        assert desk.backup_pages > before
        await desk.show(LAYOUTS["design"])
        desk.is_what_a_new_count_finds()


@on_the_desk
async def test_another_backup_is_packed(
    tmp_path: Path, work: CountedWork, grown: SmallBackup
) -> None:
    source = _written(tmp_path / "will", grown, updates=1)
    _written(tmp_path / "other", small_backup(seed=b"o" * 32))
    async with rebuilding(tmp_path, source, work) as desk:
        before = desk.backup_pages
        await desk.opened.open("other")
        await desk.opened.desk.until(
            lambda: desk.opened.host.opened_backup.phase == "open", "the other backup"
        )
        await desk.counted()
        assert work.take().packs == 1
        desk.is_what_a_new_count_finds()
        assert before is not None and desk.backup_pages is not None
        assert desk.backup_pages < before


@on_the_desk
async def test_a_page_that_is_gone_is_told_with_the_next_design(
    tmp_path: Path, work: CountedWork
) -> None:
    source = _written(tmp_path / "will", small_backup())
    async with rebuilding(tmp_path, source, work) as desk:
        (tmp_path / "will" / "page-2.png").rename(tmp_path / "page-2.png")
        await desk.show(LAYOUTS["design"])
        assert desk.backup_pages is None
        assert desk.opened.sees("Pages can't be counted")
        (tmp_path / "page-2.png").rename(tmp_path / "will" / "page-2.png")
        await desk.show()
        assert desk.backup_pages is not None
        desk.is_what_a_new_count_finds()


@on_the_desk
async def test_too_much_for_one_backup_says_so_with_every_design(
    tmp_path: Path, work: CountedWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    much = BackupFile("photo.bin", Random(2).randbytes(MAX_CIPHERTEXT_BYTES), 1)

    def read(run: RebuildRequest) -> RebuiltContents:
        return replace(read_contents(run), files=(much,))

    monkeypatch.setattr(rebuild_panel, "read_contents", read)
    source = _written(tmp_path / "will", small_backup())
    async with rebuilding(tmp_path, source, work) as desk:
        for change in LAYOUTS.values():
            await desk.show(change)
            assert desk.backup_pages is None
            assert desk.opened.sees("Too much for one backup")


@on_the_desk
async def test_no_contents_of_the_backup_are_held_after_a_count(
    tmp_path: Path, work: CountedWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    during: list[int] = []
    mine = (BackupFile("only-in-this-test.txt", b"To my sister", 1),)

    def held() -> int:
        return sum(contents.files == mine for contents in still_there(RebuiltContents))

    def read(run: RebuildRequest) -> RebuiltContents:
        contents = replace(read_contents(run), files=mine)
        during.append(held())
        return contents

    monkeypatch.setattr(rebuild_panel, "read_contents", read)
    source = _written(tmp_path / "will", small_backup())
    async with rebuilding(tmp_path, source, work) as desk:
        await desk.show(LAYOUTS["design"])
        assert during and during[0], "While they are counted they are found"
        assert held() == 0
