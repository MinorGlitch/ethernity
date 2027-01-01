"""The work and retained contents of counting pages in Add files and Rebuild."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from random import Random
from unittest.mock import Mock

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels import rebuild as rebuild_panel
from ethernity.app.desk.panels.add import AddPanel
from ethernity.app.desk.panels.rebuild import RebuildPanel
from ethernity.app.desk.panels.rebuild_facts import (
    RebuiltContents,
    read_contents,
    rebuild_to_run,
)
from ethernity.app.desk.widgets.controls import DocumentList
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.recovery import source_assessment
from tests.support.backups import SmallBackup, backup_with_update, small_backup, write_scans
from tests.support.counting import CountedWork, count_scans, count_work, edit_in_place, still_there
from tests.support.opened_backup import OpenedBackup, open_backup

SIZE = 12_000


async def pages(opened: OpenedBackup) -> int | None:
    await opened.nothing_at_work()
    panel = opened.screen.query_one(AddPanel if opened.task == "add_files" else RebuildPanel)
    shown = panel.query_one(DocumentList)
    await opened.desk.until(
        lambda: not any(row.counting for row in shown.documents), "the count of the pages"
    )
    return next(row.pages for row in shown.documents if row.kind == "backup")


async def change_design(opened: OpenedBackup) -> None:
    await opened.wait_to_see("Recovery guide")
    await opened.click("Recovery guide")
    await opened.wait_to_see("s paper size")
    await opened.press("right")
    await opened.wait_to_see("Archive")


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    count_scans(monkeypatch)
    return count_work(monkeypatch)


@pytest.fixture
def new(tmp_path: Path) -> Path:
    file = tmp_path / "a.bin"
    file.write_bytes(Random(1).randbytes(SIZE))
    return file


def _written(folder: Path, backup: SmallBackup) -> BackupSource:
    """Load only the original pages, so the user can add an update later."""
    write_scans(folder, page=backup.original.signed, sheet=backup.sheets()[:2])
    return BackupSource("folder", (folder,))


@asynccontextmanager
async def adding(folder: Path, work: CountedWork, new: Path) -> AsyncIterator[OpenedBackup]:
    """Open a backup that sheets among its pages unlock, add files and wait for the first count."""

    source = _written(folder / "will", small_backup())
    async with open_backup(folder, task="add_files", source=source, added=(new,)) as opened:
        await opened.wait_to_see("signed, unlocked", "Did you ever print an update")
        await opened.press("n")
        await opened.wait_to_see("You said")

        assert await pages(opened) is not None
        first = work.take()
        assert first.reads and first.keys
        yield opened


@pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")
async def test_coming_back_from_another_screen_looks_at_the_files_again(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new) as opened:
        before = await pages(opened)
        await opened.press("question_mark")
        await opened.desk.until(lambda: opened.task is None, "the help")
        edit_in_place(new, bytes(SIZE))
        await opened.press("escape")
        await opened.back()
        after = await pages(opened)
        assert work.take().reads == {"a.bin": 1}
        assert before is not None and after is not None and after < before


async def test_missing_unlock_sheet_invalidates_the_page_count(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    async with adding(tmp_path, work, new) as opened:
        # The original reading succeeded, but the next count can no longer unlock it.
        (tmp_path / "will" / "sheet-2.png").unlink()
        await change_design(opened)
        assert await pages(opened) is None
        assert opened.sees("Check the files and the options.")


async def test_changing_design_reuses_the_size_without_holding_new_files(
    new: Path, tmp_path: Path, work: CountedWork
) -> None:
    during: list[int] = []
    work.after_the_next_read(new, lambda: during.append(work.contents_held))
    async with adding(tmp_path, work, new) as opened:
        await change_design(opened)
        assert await pages(opened) is not None
        done = work.take()
        assert not done.reads and done.keys == 0
        assert during and during[0]
        assert work.contents_held == 0


@asynccontextmanager
async def rebuilding(
    folder: Path, work: CountedWork, backup: SmallBackup | None = None
) -> AsyncIterator[OpenedBackup]:
    source = _written(folder / "will", backup or small_backup())
    async with open_backup(folder, task="rebuild", source=source) as opened:
        await opened.wait_to_see("signed, unlocked")
        await pages(opened)
        assert work.take().packs
        yield opened


async def test_print_changes_neither_repack_nor_look_for_sheets_again(
    tmp_path: Path, work: CountedWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    look = Mock(wraps=source_assessment.source_files_version)
    monkeypatch.setattr(source_assessment, "source_files_version", look)
    async with rebuilding(tmp_path, work) as opened:
        look.reset_mock()
        await change_design(opened)
        assert await pages(opened) is not None
        look.assert_not_called()
        assert work.take().packs == 0
        rebuild_to_run(opened.tasks.rebuild, tmp_path)
        look.assert_called()


async def test_rebuild_repacks_for_a_new_version_and_another_backup(
    tmp_path: Path, work: CountedWork
) -> None:
    grown = backup_with_update({"photos/a.jpg": Random(1).randbytes(SIZE)}, one_code=1_200)
    later = write_scans(tmp_path / "later", page=grown.updates[0].signed)
    _written(tmp_path / "other", small_backup(seed=b"o" * 32))
    async with rebuilding(tmp_path, work, grown) as opened:
        before = await pages(opened)
        await opened.wait_to_see("Did you ever print an update 01?")
        await opened.press("y")
        await opened.pick("Load the newer update", later.name)
        await opened.wait_to_see("Did you ever print an update 02?")
        after = await pages(opened)
        assert work.take().packs == 1
        assert before is not None and after is not None and after > before

        await opened.open("other")
        await opened.desk.until(
            lambda: opened.host.opened_backup.phase == "open", "the other backup"
        )
        other = await pages(opened)
        assert work.take().packs == 1
        assert other is not None and other < after


async def test_a_page_that_is_gone_is_told_with_the_next_design(
    tmp_path: Path, work: CountedWork
) -> None:
    async with rebuilding(tmp_path, work) as opened:
        page = tmp_path / "will" / "page-2.png"
        moved = page.rename(tmp_path / "page-2.png")
        await change_design(opened)
        assert await pages(opened) is None
        assert opened.sees("Pages can't be counted")
        moved.rename(page)
        await opened.press("left")
        await opened.wait_to_see("Sentinel")
        assert await pages(opened) is not None


async def test_size_warning_survives_a_design_change(
    tmp_path: Path, work: CountedWork, monkeypatch: pytest.MonkeyPatch
) -> None:
    much = BackupFile("photo.bin", Random(2).randbytes(MAX_CIPHERTEXT_BYTES), 1)

    def read(run: RebuildRequest) -> RebuiltContents:
        return replace(read_contents(run), files=(much,))

    monkeypatch.setattr(rebuild_panel, "read_contents", read)
    async with rebuilding(tmp_path, work) as opened:
        await opened.wait_to_see("Too much for one backup")
        await change_design(opened)
        assert await pages(opened) is None
        assert opened.sees("Too much for one backup")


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
    async with rebuilding(tmp_path, work) as opened:
        await change_design(opened)
        assert await pages(opened) is not None
        assert during and during[0], "While they are counted they are found"
        assert held() == 0
