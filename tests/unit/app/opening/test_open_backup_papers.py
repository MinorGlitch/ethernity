"""Which papers belong to the current reading when files change or a trial fails."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, Unlocks
from ethernity.app.desk.opening.open_backup import OpenBackup
from tests.support.backups import PASSPHRASE, small_backup, write_codes, write_scans
from tests.unit.app.opening.backups import load, read, snapshot_of

pytestmark = pytest.mark.usefixtures("scans")


@pytest.fixture
def backup(pages: Path) -> OpenBackup:
    return load(BackupSource("folder", (pages,)))


def test_an_unlock_from_an_earlier_attempt_is_ignored(backup: OpenBackup) -> None:
    locked = snapshot_of(backup)
    backup.use_passphrase("first try")
    first = Unlocks(backup.reading(), locked)
    backup.note(first)
    assert backup.papers("reading").unlocking

    backup.use_passphrase("second try")
    assert not backup.papers("reading").unlocking
    backup.note(first)
    assert not backup.papers("reading").unlocking


def test_a_failed_trial_restores_the_original_papers(backup: OpenBackup, blank: Path) -> None:
    backup.use_passphrase(PASSPHRASE)
    assert read(backup).phase == "open"
    before = backup.reading()

    backup.add_pages([blank])
    assert read(backup).phase == "failed"
    assert backup.end_trial()

    assert backup.source == before.source
    assert backup.reading().read_before == before.read_before
    assert blank not in {paper.file for paper in backup.papers("reading").papers}
    assert read(backup).phase == "open"


@pytest.mark.parametrize("as_folder", [False, True], ids=["files", "folder"])
def test_a_page_first_loaded_as_a_shard_can_be_added_as_a_page(
    backup: OpenBackup, tmp_path: Path, as_folder: bool
) -> None:
    update = small_backup(updates=1).updates[0]
    folder = write_scans(tmp_path / "update", page=update.signed)
    pages = sorted(folder.iterdir())
    first = pages[0]
    backup.load_sheets([first])
    assert read(backup).sheets[0].fault == "no_sheet"

    backup.add_pages([folder] if as_folder else pages)
    assert read(backup).documents == 2
    assert backup.sheet_files == ()

    sheet = write_codes(tmp_path / "shard.txt", small_backup().sheets()[:1])
    backup.load_sheets([sheet])
    assert read(backup).sheets[0].fits
    papers = backup.papers("locked").papers
    assert [paper.kind for paper in papers if paper.file == first] == ["page"]
    assert [paper.file for paper in papers if paper.kind == "shard"] == [sheet]


@pytest.mark.parametrize("closed_between", [False, True])
def test_the_next_backup_retains_no_pages_or_shard_codes(
    backup: OpenBackup, tmp_path: Path, closed_between: bool
) -> None:
    shard = write_codes(tmp_path / "shard.txt", small_backup().sheets()[:1])
    backup.load_sheets([shard])
    assert read(backup).sheets[0].fits
    found = backup.reading().read_before.found_in(shard)
    assert found is not None and found.frames

    if closed_between:
        backup.close()
        assert backup.papers("nothing").needed is not None
    backup.load(BackupSource("files", (tmp_path / "next.jpg",)))

    assert not backup.papers("reading").papers
    assert not backup.reading().read_before.files
    assert not backup.sheet_files
