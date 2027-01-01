"""Cancelled or overlapping readings cannot leave another backup with the wrong files."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.core.execution_control import OperationCancelled
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_scan
from tests.support.counting import CountedScans
from tests.unit.app.opening.backups import load, read


def test_a_cancelled_scan_reports_no_broken_file_and_releases_the_listener(
    pictures: tuple[Path, ...], scans: CountedScans
) -> None:
    first, next_page = pictures[:2]
    backup = OpenBackup()
    backup.load(BackupSource("files", (first,)))

    def cancel() -> None:
        raise OperationCancelled

    scans.after_the_next(first, cancel)
    with pytest.raises(OperationCancelled):
        read(backup)

    # A separate scan in the same thread must not reach the cancelled reading.
    frames_from_scan([str(next_page)])
    (paper,) = backup.papers("reading").papers
    assert paper.file == first and paper.state == "reading"
    assert not paper.fault


def test_overlapping_readings_show_only_their_own_pages(
    pictures: tuple[Path, ...], scans: CountedScans
) -> None:
    together = Barrier(2, timeout=30)
    first, second = pictures[:2]
    scans.after_the_next(first, together.wait)
    scans.after_the_next(second, together.wait)

    def shown(page: Path) -> set[Path | None]:
        backup = load(BackupSource("files", (page,)))
        return {paper.file for paper in backup.papers("problem").papers if paper.state == "read"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(shown, (first, second))) == [{first}, {second}]
