"""Each way that is offered for a refused task is taken here, and then the task can go on."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenTask
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.formats.extension_mode import UpdateMode
from tests.support.backups import PASSPHRASE, SmallBackup, small_backup, write_codes, write_scans

pytestmark = pytest.mark.slow

Pages = dict[str, tuple]


def _read(opened: OpenBackup) -> None:
    if opened.needs_reading:
        reading = opened.reading()
        assert opened.store(reading, read_backup(reading))


def _open(folder: Path, **pages: tuple) -> OpenBackup:
    opened = OpenBackup()
    opened.load(BackupSource.from_paths([write_scans(folder / "will", **pages)]))
    opened.use_passphrase(PASSPHRASE)
    _read(opened)
    return opened


def _keys(opened: OpenBackup, task: OpenTask) -> list[str]:
    refusal = opened.refusal(task)
    return [way.key for way in refusal.ways] if refusal is not None else []


def _sheets_without_recovery_sheets(backup: SmallBackup) -> tuple[Pages, tuple]:
    return {"sign": backup.signing_sheets()}, backup.sheets()[:2]


def _one_recovery_sheet(backup: SmallBackup) -> tuple[Pages, tuple]:
    sheets = backup.sheets()
    return {"sheet": sheets[:1]}, sheets[1:2]


def _one_signing_sheet(backup: SmallBackup) -> tuple[Pages, tuple]:
    signing = backup.signing_sheets()
    return {"sheet": backup.sheets()[:2], "sign": signing[:1]}, signing[1:]


def _nothing_for_a_sealed_one(backup: SmallBackup) -> tuple[Pages, tuple]:
    return {}, backup.signing_sheets()


@pytest.mark.parametrize(
    "task, sealed, make, key",
    [
        ("rebuild", False, _sheets_without_recovery_sheets, "add_sheets"),
        ("rebuild", False, _one_recovery_sheet, "add_sheets"),
        ("rebuild", False, _one_signing_sheet, "add_signing_pages"),
        ("replace_recovery_docs", True, _nothing_for_a_sealed_one, "add_signing_sheets"),
    ],
)
def test_loading_what_is_offered_makes_the_task_possible(
    tmp_path: Path,
    task: OpenTask,
    sealed: bool,
    make: Callable[[SmallBackup], tuple[Pages, tuple]],
    key: str,
) -> None:
    backup = small_backup(sealed=sealed)
    among_pages, missing = make(backup)
    opened = _open(tmp_path, page=backup.signed, **among_pages)
    assert opened.why_not(task)
    assert _keys(opened, task) == [key]

    files = sorted(write_scans(tmp_path / "more", more=missing).iterdir())
    if key == "add_signing_pages":
        opened.add_pages(files)
    elif key == "add_signing_sheets":
        opened.add_sheets(files, keep_passphrase=True)
    else:
        opened.add_sheets(files)
    _read(opened)
    if key == "add_sheets":
        assert opened.phase == "open"
    assert opened.why_not(task) is None
    assert _keys(opened, task) == []


def test_a_missing_update_can_be_loaded(tmp_path: Path) -> None:
    from_core = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    original, first, second = from_core.documents
    opened = _open(tmp_path, page=(*original.signed, *second.signed))
    assert "Load that one too" in (opened.why_not("add_files") or "")
    assert _keys(opened, "add_files") == ["add_files"]
    opened.add_pages(sorted(write_scans(tmp_path / "more", more=first.signed).iterdir()))
    _read(opened)
    assert opened.why_not("add_files") is None


def test_typed_text_offers_no_more_pages(tmp_path: Path) -> None:
    original, _, second = small_backup(updates=2, mode=UpdateMode.INCREMENTAL).documents
    codes = write_codes(tmp_path / "codes.txt", (*original.signed, *second.signed))
    opened = OpenBackup()
    opened.load(BackupSource("export", (codes,)))
    opened.use_passphrase(PASSPHRASE)
    _read(opened)
    assert "Load that one too" in (opened.why_not("add_files") or "")
    assert _keys(opened, "add_files") == []


def test_nothing_to_load_is_offered_when_something_has_to_be_taken_out(tmp_path: Path) -> None:
    opened = _open(tmp_path, page=small_backup(updates=1, twice=True).signed)
    assert "Take one out" in (opened.why_not("add_files") or "")
    assert _keys(opened, "add_files") == []


def test_a_sealed_backup_offers_nothing_for_add_files(tmp_path: Path) -> None:
    opened = _open(tmp_path, page=small_backup(sealed=True).signed)
    assert opened.why_not("add_files")
    assert _keys(opened, "add_files") == []
