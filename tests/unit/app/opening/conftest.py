"""Real QR images for opening tests. Decode each test's files independently."""

from __future__ import annotations

from pathlib import Path
from shutil import copytree

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.opening.open_backup import OpenBackup
from tests.support.backups import PASSPHRASE, small_backup, write_codes, write_scans
from tests.support.counting import CountedScans, count_scans, write_picture
from tests.unit.app.opening.backups import load, snapshot_of


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    return count_scans(monkeypatch)


@pytest.fixture(scope="session")
def pictures(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ...]:
    """The original's three pages and signature, read only."""
    folder = write_scans(tmp_path_factory.mktemp("pictures"), page=small_backup().signed)
    return tuple(sorted(folder.iterdir()))


@pytest.fixture
def pages(pictures: tuple[Path, ...], tmp_path: Path) -> Path:
    """A private copy for scans that move, rewrite, or remove files."""
    return copytree(pictures[0].parent, tmp_path / "pages")


@pytest.fixture
def blank(tmp_path: Path) -> Path:
    return write_picture(tmp_path / "blank.png")


@pytest.fixture(scope="session")
def updated_source(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[BackupSource, OpenBackupSnapshot]:
    """Read the original and both cumulative updates once, keeping only immutable facts."""
    path = tmp_path_factory.mktemp("updated") / "codes.txt"
    source = BackupSource("export", (write_codes(path, small_backup(updates=2).signed),))
    return source, snapshot_of(load(source, PASSPHRASE))


@pytest.fixture
def updated(updated_source: tuple[BackupSource, OpenBackupSnapshot]) -> OpenBackup:
    """A fresh session and request for each test, with no inherited answers or selected version."""
    source, snapshot = updated_source
    backup = OpenBackup()
    backup.load(source)
    backup.use_passphrase(PASSPHRASE)
    assert backup.store(backup.reading(), snapshot)
    return backup
