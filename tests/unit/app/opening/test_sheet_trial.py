"""Sheets that are loaded into an open backup take the place of its passphrase, if they can."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.encoding.framing import Frame
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import rebuild
from tests.support.backups import PASSPHRASE, SmallBackup, small_backup, write_codes, write_scans

pytestmark = pytest.mark.slow


def _read(opened: OpenBackup) -> None:
    reading = opened.reading()
    assert opened.store(reading, read_backup(reading))


def _open(folder: Path, *sheets: Frame, backup: SmallBackup | None = None) -> OpenBackup:
    opened = OpenBackup()
    pages = write_scans(folder / "will", page=(backup or small_backup()).signed, sheet=sheets)
    opened.load(BackupSource.from_paths([pages]))
    opened.use_passphrase(PASSPHRASE)
    _read(opened)
    assert opened.phase == "open"
    return opened


def _load(
    opened: OpenBackup, file: Path, sheets: Iterable[Frame], *, signing_key: bool = False
) -> str | None:
    opened.load_sheets([write_codes(file, sheets)], signing_key=signing_key)
    _read(opened)
    return opened.end_trial()


def test_one_sheet_after_the_other_ends_with_the_sheets_in_place_of_the_passphrase(
    tmp_path: Path,
) -> None:
    sheets = small_backup().sheets(needed=3, total=3)
    opened = _open(tmp_path, sheets[0])

    words = _load(opened, tmp_path / "second.txt", sheets[1:2])
    assert words == ("1 more shard needed: 3. The passphrase still opens this backup.")
    assert (opened.phase, opened.has_passphrase) == ("open", True)
    assert opened.sheet_files == (tmp_path / "second.txt",)
    # It is really as open as before, also for the task that reads it next.
    assert read_backup(opened.reading()) == opened.snapshot
    assert opened.why_not("rebuild") == (
        "Found 2 of the 3 shards needed. "
        "Load another, or move the one among the pages out of the folder."
    )

    assert _load(opened, tmp_path / "third.txt", sheets[2:]) is None
    assert (opened.phase, opened.has_passphrase) == ("open", False)
    assert opened.why_not("rebuild") is None


def test_a_sheet_of_another_backup_is_named_and_the_backup_stays_open(tmp_path: Path) -> None:
    opened = _open(tmp_path, small_backup().sheets()[0])
    other = small_backup(seed=b"o" * 32).sheets()[:1]
    words = _load(opened, tmp_path / "other.txt", other)
    assert words == "Shard 1 of another backup. The passphrase still opens this backup."
    assert (opened.phase, opened.has_passphrase) == ("open", True)


def test_sheets_that_wait_open_the_backup_once_the_missing_one_is_among_new_pages(
    tmp_path: Path,
) -> None:
    sheets = small_backup().sheets(needed=3, total=3)
    opened = _open(tmp_path, sheets[0])
    _load(opened, tmp_path / "second.txt", sheets[1:2])

    opened.add_pages([write_scans(tmp_path / "more", page=small_backup().signed)])
    _read(opened)
    assert opened.end_trial() is None
    # Still too few: the passphrase is back, and nothing that was loaded is forgotten.
    _read(opened)
    assert (opened.phase, opened.has_passphrase) == ("open", True)
    assert opened.sheet_files == (tmp_path / "second.txt",)

    opened.add_pages([write_scans(tmp_path / "third", sheet=sheets[2:])])
    _read(opened)
    assert opened.end_trial() is None
    assert (opened.phase, opened.has_passphrase) == ("open", False)
    assert opened.why_not("rebuild") is None


def test_a_rebuild_goes_on_without_sheets_that_wait_for_more(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    assert _load(opened, tmp_path / "first.txt", small_backup().sheets()[:1]) == (
        "1 more shard needed: 2 or 3. The passphrase still opens this backup."
    )
    assert opened.why_not("rebuild") is None
    assert opened.snapshot is not None
    assert opened.snapshot.rebuild_prints_passphrase
    count = opened.snapshot.sheet_count("passphrase")
    assert count is not None and count.loaded == (1,)

    # The core takes a passphrase or sheets, never both.
    opened.say_newest_is_last()
    state = RebuildRequest(output_dir=tmp_path / "out")
    opened.activate("rebuild", state)
    assert (state.passphrase, state.recovery_payload_files) == (PASSPHRASE, [])
    result = rebuild(state)
    assert result.output_paths and all(path.is_file() for path in result.output_paths)


def test_signing_key_sheets_among_the_pages_wait_for_all_recovery_sheets(tmp_path: Path) -> None:
    opened = _open(tmp_path, *small_backup().signing_sheets())
    _load(opened, tmp_path / "first.txt", small_backup().sheets()[:1])
    assert opened.why_not("rebuild") == "Found 1 of the 2 shards needed. Load another."


def test_a_typed_passphrase_takes_the_place_of_sheets_that_wait(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    _load(opened, tmp_path / "first.txt", small_backup().sheets()[:1])
    opened.use_passphrase(PASSPHRASE)
    assert opened.sheet_files == ()


def test_recovery_sheets_in_place_of_signing_key_sheets_are_not_loaded(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    words = _load(opened, tmp_path / "s.txt", small_backup().sheets()[:2], signing_key=True)
    assert words == "This is not a signing-key shard. The passphrase still opens this backup."
    assert (opened.phase, opened.has_passphrase, opened.sheet_files) == ("open", True, ())


def test_signing_key_sheets_in_place_of_recovery_sheets_are_named(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    words = _load(opened, tmp_path / "s.txt", small_backup().signing_sheets())
    assert words == "This is a signing-key shard. The passphrase still opens this backup."
    assert (opened.phase, opened.has_passphrase) == ("open", True)


def test_a_signing_key_sheet_of_another_backup_is_named(tmp_path: Path) -> None:
    backup, stranger = small_backup(sealed=True), small_backup(seed=b"o" * 32)
    opened = _open(tmp_path, backup=backup)
    other = stranger.signing_sheets()[:1]
    words = _load(opened, tmp_path / "other.txt", other, signing_key=True)
    assert words == "Signing-key shard 1 of another backup. It is not used."
    right = _load(opened, tmp_path / "right.txt", backup.signing_sheets(), signing_key=True)
    assert right is None
    assert opened.sheet_files == (tmp_path / "right.txt",)
    assert opened.why_not("replace_recovery_docs") is None


def test_a_wrong_sheet_beside_the_sheets_that_opened_the_backup_is_named(tmp_path: Path) -> None:
    opened = OpenBackup()
    opened.load(BackupSource.from_paths([write_scans(tmp_path / "w", page=small_backup().signed)]))
    opened.load_sheets([write_codes(tmp_path / "right.txt", small_backup().sheets()[:2])])
    _read(opened)
    assert (opened.phase, opened.end_trial()) == ("open", None)
    other = small_backup(seed=b"o" * 32).sheets()[:1]
    assert _load(opened, tmp_path / "o.txt", other) == "Shard 1 of another backup. It is not used."
    assert opened.phase == "open"


def test_a_locked_backup_has_nothing_to_put_back(tmp_path: Path) -> None:
    opened = OpenBackup()
    pages = write_scans(tmp_path / "will", page=small_backup().signed)
    opened.load(BackupSource.from_paths([pages]))
    _read(opened)
    assert _load(opened, tmp_path / "first.txt", small_backup().sheets()[:1]) is None
    assert (opened.phase, opened.sheet_files) == ("locked", (tmp_path / "first.txt",))


def test_a_trial_does_not_touch_a_backup_that_was_opened_since(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    opened.load_sheets([write_codes(tmp_path / "first.txt", small_backup().sheets()[:1])])
    opened.load(BackupSource("text", text="another"))
    assert opened.end_trial() is None
    assert not opened.has_passphrase


def _open_with_sheets(folder: Path, **more: Iterable[Frame]) -> OpenBackup:
    """Open with the two sheets among the pages. No passphrase was typed."""
    opened = OpenBackup()
    sheets = small_backup().sheets()[:2]
    pages = write_scans(folder / "will", page=small_backup().signed, sheet=sheets, **more)
    opened.load(BackupSource.from_paths([pages]))
    _read(opened)
    assert (opened.phase, opened.has_passphrase) == ("open", False)
    return opened


def _add(opened: OpenBackup, folder: Path, **pages: Iterable[Frame]) -> str | None:
    opened.add_pages([write_scans(folder, **pages)])
    _read(opened)
    return opened.end_trial()


@pytest.mark.parametrize(
    ("make", "words"),
    [
        (
            lambda other: {"sheet": other.sheets()[:1]},
            "Shard 1 of another backup. Nothing is added.",
        ),
        (
            lambda other: {"page": other.original.pages[:1]},
            "Some pages are missing. Nothing is added.",
        ),
        (
            lambda other: {"page": other.signed},
            "These pages don't fit this backup. Nothing is added.",
        ),
        (
            lambda other: {"sign": other.signing_sheets()[:1]},
            "Signing-key shard 1 of another backup. Nothing is added.",
        ),
    ],
    ids=["a shard", "a part of its pages", "its pages", "a signing-key shard"],
)
def test_pages_of_another_backup_are_not_added_to_an_open_one(
    tmp_path: Path, make: Callable[[SmallBackup], dict], words: str
) -> None:
    opened = _open_with_sheets(tmp_path)
    before = opened.source
    assert _add(opened, tmp_path / "later", **make(small_backup(seed=b"o" * 32))) == words
    assert opened.source == before
    if opened.needs_reading:
        _read(opened)
    assert opened.phase == "open"
    # It is really as open as before, also for the task that reads it next.
    assert read_backup(opened.reading()) == opened.snapshot
    assert opened.why_not("rebuild") is None


@pytest.mark.parametrize("document", [0, 1], ids=["its original", "its update"])
def test_pages_of_another_backup_are_not_added_beside_a_passphrase(
    tmp_path: Path, document: int
) -> None:
    opened = _open(tmp_path)
    before = opened.reading()
    other = small_backup(updates=1, seed=b"o" * 32).documents[document]
    # The core opens the backup with the update, but then no task except Restore could go on.
    words = _add(opened, tmp_path / "later", page=other.signed)
    assert words == "These pages don't fit this backup. Nothing is added."
    assert (opened.phase, opened.reading()) == ("open", before)
    assert opened.why_not("add_files") is None


def test_a_wrong_sheet_among_good_pages_is_named(tmp_path: Path) -> None:
    backup, other = small_backup(updates=1), small_backup(seed=b"o" * 32)
    opened = OpenBackup()
    pages = write_scans(tmp_path / "will", page=backup.original.signed)
    opened.load(BackupSource.from_paths([pages]))
    opened.use_passphrase(PASSPHRASE)
    _read(opened)
    more = {"page": backup.updates[0].signed, "sheet": other.sheets()[:1]}
    words = _add(opened, tmp_path / "later", **more)
    assert words == "Shard 1 of another backup. It is not used."
    assert opened.snapshot is not None and opened.snapshot.newest is not None
    assert (opened.phase, opened.snapshot.newest.index) == ("open", 1)


def test_pages_that_do_not_open_beside_waiting_sheets_are_taken_back(tmp_path: Path) -> None:
    opened = _open(tmp_path)
    _load(opened, tmp_path / "first.txt", small_backup().sheets()[:1])
    before = opened.reading()
    other = small_backup(seed=b"o" * 32)
    # First the sheets alone are tried, then the passphrase again. Neither can open these pages.
    assert _add(opened, tmp_path / "later", page=other.original.pages[:1]) is None
    _read(opened)
    assert opened.end_trial() == "Some pages are missing. Nothing is added."
    assert opened.reading() == before
    _read(opened)
    assert (opened.phase, opened.has_passphrase) == ("open", True)


def test_more_pages_of_a_locked_backup_are_added_as_they_are(tmp_path: Path) -> None:
    opened = OpenBackup()
    pages = write_scans(tmp_path / "will", page=small_backup().signed)
    opened.load(BackupSource.from_paths([pages]))
    _read(opened)
    assert _add(opened, tmp_path / "later", sheet=small_backup().sheets()[:1]) is None
    assert opened.source == BackupSource("files", (pages, tmp_path / "later"))
