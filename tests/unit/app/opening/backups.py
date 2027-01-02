"""Test setup for opening a real backup without a screen."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.opening.open_backup import OpenBackup


def snapshot_of(backup: OpenBackup) -> OpenBackupSnapshot:
    assert backup.snapshot is not None
    return backup.snapshot


def read(backup: OpenBackup) -> OpenBackupSnapshot:
    """Apply progress to the open backup as the desk does during a reading."""
    reading = backup.reading()
    found = read_backup(replace(reading, tell=backup.note))
    backup.forget_lost_scans()
    assert backup.store(reading, found)
    return snapshot_of(backup)


def load(
    source: BackupSource, passphrase: str | None = None, *sheets: Path, allow_unsigned: bool = False
) -> OpenBackup:
    backup = OpenBackup()
    backup.load(source)
    if passphrase is not None:
        backup.use_passphrase(passphrase)
    if sheets:
        backup.add_sheets(sheets, keep_passphrase=passphrase is not None)
    if allow_unsigned:
        backup.allow_unsigned_pages(True)
    read(backup)
    return backup
