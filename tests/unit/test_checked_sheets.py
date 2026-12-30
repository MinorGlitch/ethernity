"""Telling for each loaded recovery sheet whether it belongs to the backup."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.encoding.framing import Frame
from ethernity.jobs.shared.recovery.recovery_inputs import (
    CheckedSheet,
    SheetsIn,
    SheetTarget,
    check_sheets,
    count_sheets,
)
from tests.support.backups import SmallBackup, small_backup


@pytest.fixture(scope="module")
def backup() -> SmallBackup:
    return small_backup()


@pytest.fixture(scope="module")
def stranger() -> SmallBackup:
    return small_backup(seed=b"o" * 32)


def check(backup: SmallBackup, *files: tuple[Frame, ...]) -> tuple[CheckedSheet, ...]:
    document = backup.original
    target = SheetTarget(document.doc_hash, document.signer)
    carriers = [
        SheetsIn(frames, Path(f"sheet-{place}.pdf")) for place, frames in enumerate(files, start=1)
    ]
    return check_sheets(carriers, [target])


def fits(sheets: tuple[CheckedSheet, ...]) -> list[bool]:
    return [sheet.fits for sheet in sheets]


def test_sheets_of_the_backup_fit_and_are_counted(backup: SmallBackup) -> None:
    one, _, three = backup.sheets()

    sheets = check(backup, (one,), (three,))
    count = count_sheets(sheets, "passphrase")

    assert fits(sheets) == [True, True]
    assert [sheet.words for sheet in sheets] == ["Shard 1 of 3", "Shard 3 of 3"]
    assert {sheet.backup_id for sheet in sheets} == {backup.original.fingerprint[:16]}
    assert [sheet.file for sheet in sheets] == [Path("sheet-1.pdf"), Path("sheet-2.pdf")]
    assert count is not None
    assert (count.loaded, count.needed, count.total) == ((1, 3), 2, 3)
    assert count.complete
    assert count.words == "2 of 2 shards needed"


def test_with_too_few_sheets_it_says_which_ones_help(backup: SmallBackup) -> None:
    count = count_sheets(check(backup, backup.sheets()[:1]), "passphrase")

    assert count is not None
    assert not count.complete
    assert count.missing == 1
    assert count.others == (2, 3)
    assert count.words == "1 more shard needed: 2 or 3"
    assert count.shard_words == "1 more shard needed: 2 or 3"


def test_the_same_sheet_twice_counts_once(backup: SmallBackup) -> None:
    one = backup.sheets()[0]

    sheets = check(backup, (one,), (one,))
    count = count_sheets(sheets, "passphrase")

    assert fits(sheets) == [True, True]
    assert count is not None
    assert count.loaded == (1,)


def test_a_sheet_of_another_backup_does_not_hide_the_right_ones(
    backup: SmallBackup, stranger: SmallBackup
) -> None:
    one, two, _ = backup.sheets()

    sheets = check(backup, (stranger.sheets()[0],), (one,), (two,))
    count = count_sheets(sheets, "passphrase")

    assert fits(sheets) == [False, True, True]
    assert sheets[0].words == "Shard 1 of another backup"
    assert count is not None
    assert count.complete


def test_a_sheet_that_was_changed_can_not_be_verified(backup: SmallBackup) -> None:
    sheet = backup.changed_sheet()

    sheets = check(backup, (sheet,))

    assert fits(sheets) == [False]
    assert sheets[0].words == "Shard 1 can't be verified"
    assert count_sheets(sheets, "passphrase") is None


def test_sheets_of_two_sets_are_not_mixed(backup: SmallBackup) -> None:
    old, new = backup.sheets(), backup.sheets(needed=3, total=5)

    sheets = check(backup, (old[0],), (new[0],), (new[1],), (new[2],))
    count = count_sheets(sheets, "passphrase")

    assert fits(sheets) == [False, True, True, True]
    assert sheets[0].words == "Shard 1 of another set"
    assert count is not None
    assert (count.loaded, count.needed, count.total) == ((1, 2, 3), 3, 5)


def test_signing_key_sheets_are_counted_on_their_own(backup: SmallBackup) -> None:
    sheets = check(backup, backup.sheets()[:1], backup.signing_sheets()[:1])
    signing = count_sheets(sheets, "signing_key")

    assert [sheet.kind for sheet in sheets] == ["passphrase", "signing_key"]
    assert sheets[1].words == "Signing-key shard 1 of 2"
    assert signing is not None
    assert signing.words == "1 more signing-key shard needed: 2"
    assert signing.shard_words == "1 more signing-key shard needed: 2"


def test_a_sheet_that_can_not_be_read_says_so(backup: SmallBackup) -> None:
    sheets = check(backup, (replace(backup.sheets()[0], data=b"nothing"),))

    assert (sheets[0].fits, sheets[0].kind, sheets[0].number) == (False, None, None)
    assert sheets[0].words == "This shard can't be read"


def test_a_file_without_sheets_says_so(backup: SmallBackup) -> None:
    sheets = check(backup, backup.original.signed)

    assert [sheet.words for sheet in sheets] == ["No shard in it"]


def test_a_sheet_does_not_show_what_is_on_it(backup: SmallBackup) -> None:
    frame = backup.sheets()[0]

    assert repr(frame.data) not in repr(check(backup, (frame,)))
    assert repr(frame.data) not in repr(SheetsIn((frame,)))
