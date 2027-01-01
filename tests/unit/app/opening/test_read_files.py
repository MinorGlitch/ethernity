"""Which codes belong to each page, and what survives a second reading."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from ethernity.app.desk.opening.read_files import (
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadFiles,
    codes_in,
)
from tests.support.backups import frame, small_backup

PAGE, OTHER, SHARD = Path("page-1.jpg"), Path("page-2.jpg"), Path("shard.jpg")


def test_a_repeated_code_counts_once_per_document_and_stays_private() -> None:
    document = small_backup().original
    first = document.pages[0]
    other = frame(b"private payload")
    frames = [first, other, first, document.signature]

    found = codes_in(PAGE, frames)

    assert found.documents == (
        DocumentCodes(first.doc_id, first.total, frozenset({0})),
        DocumentCodes(other.doc_id, 1, frozenset({0})),
    )
    assert (found.codes, found.page_codes) == (4, 2)
    assert found.signatures == {first.doc_id}
    assert found.frames == tuple(frames)
    assert "private payload" not in repr(found)


def test_an_uppercase_pdf_can_hold_more_than_one_page() -> None:
    pdf = Path("BACKUP.PDF")
    waiting = ReadFiles().after(Expected((pdf,)))
    assert not waiting.files[0].is_one_page
    assert not codes_in(pdf, [frame()]).one_page


def test_a_shard_beside_a_page_does_not_replace_it() -> None:
    backup = small_backup()
    sheet = backup.signing_sheets()[0]
    mixed = codes_in(PAGE, [backup.original.pages[0], sheet])
    alone = codes_in(SHARD, [sheet])

    page, shard = ReadFiles().after(mixed).after(alone).files

    assert not page.is_shard
    assert shard.is_shard
    assert mixed.sheets[0].kind == "signing_key"


def test_an_unreadable_shard_keeps_its_fault_beside_a_readable_one() -> None:
    backup = small_backup()
    good, damaged, _ = backup.sheets()
    found = codes_in(SHARD, [good, replace(damaged, data=b"junk")])

    assert [(sheet.number, sheet.fault) for sheet in found.sheets] == [
        (1, "another_backup"),
        (None, "not_read"),
    ]
    assert {sheet.backup_id for sheet in found.sheets} == {backup.original.fingerprint[:16]}


def test_only_a_fresh_reading_can_remove_a_missing_page() -> None:
    before = ReadFiles().after(FileCodes(PAGE)).after(FileCodes(OTHER)).after(PagesRead())
    before = before.after(Expected((SHARD,), as_shards=True)).after(FileCodes(SHARD))

    reading = before.after(Expected(()))
    assert reading.after(PagesRead()).files == before.files

    better = FileCodes(OTHER, codes=9)
    again = reading.after(better)
    assert again.found_in(PAGE) is not None
    done = again.after(PagesRead())
    assert done.found_in(PAGE) is None
    assert done.found_in(OTHER) == better
    assert done.found_in(SHARD) is not None
