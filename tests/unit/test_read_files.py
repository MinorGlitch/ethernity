"""What was read of each file of a backup, step by step."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.read_files import (
    Began,
    DocumentCodes,
    Expected,
    FileCodes,
    PagesRead,
    ReadFile,
    ReadFiles,
    ReadStep,
    codes_in,
)
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet
from tests.support.backups import SmallBackup, frame, small_backup

ONE, TWO = b"\x01" * DOC_ID_LEN, b"\x02" * DOC_ID_LEN
PAGE, OTHER, SHARD = Path("page-1.jpg"), Path("page-2.jpg"), Path("shard.jpg")
A_SHARD = CheckedSheet(file=SHARD, kind="passphrase", number=1, needed=2, total=3, words="Shard 1")


@pytest.fixture(scope="module")
def backup() -> SmallBackup:
    return small_backup()


def codes_of(document: bytes, *places: int, total: int = 9) -> list[Frame]:
    return [frame(b"part", doc_id=document, index=place, total=total) for place in places]


def signature_of(document: bytes) -> Frame:
    return frame(b"signature", frame_type=FrameType.AUTH, doc_id=document)


def after(*steps: ReadStep) -> ReadFiles:
    read = ReadFiles()
    for step in steps:
        read = read.after(step)
    return read


def states(read: ReadFiles) -> list[tuple[Path, str]]:
    return [(item.file, item.state) for item in read.files]


def test_the_codes_of_a_photo_are_sorted_into_places_and_the_signature() -> None:
    frames = [*codes_of(ONE, 4, 3, 5, 5), signature_of(ONE)]

    found = codes_in(PAGE, frames)

    assert found.file == PAGE
    assert found.documents == (DocumentCodes(ONE, 9, frozenset({3, 4, 5})),)
    assert (found.codes, found.page_codes) == (5, 3)
    assert found.sheets == ()
    assert found.signatures == {ONE}
    assert found.fault is None
    assert found.frames == tuple(frames)


def test_the_codes_of_two_documents_are_kept_apart() -> None:
    found = codes_in(PAGE, [*codes_of(ONE, 7, 8), *codes_of(TWO, 0, total=4)])

    assert found.documents == (
        DocumentCodes(ONE, 9, frozenset({7, 8})),
        DocumentCodes(TWO, 4, frozenset({0})),
    )
    assert found.page_codes == 3


@pytest.mark.parametrize(
    ("name", "one_page"), [("page.jpg", True), ("backup.pdf", False), ("BACKUP.PDF", False)]
)
def test_only_a_photo_is_sure_to_show_one_page(name: str, one_page: bool) -> None:
    assert codes_in(Path(name), codes_of(ONE, 0)).one_page is one_page


@pytest.mark.parametrize(
    ("make", "kind"), [("sheets", "passphrase"), ("signing_sheets", "signing_key")]
)
def test_a_shard_is_found_as_it_names_itself(backup: SmallBackup, make: str, kind: str) -> None:
    shards: Sequence[Frame] = getattr(backup, make)(needed=2, total=3)

    (sheet,) = codes_in(SHARD, shards[1:2]).sheets

    assert (sheet.kind, sheet.number, sheet.needed, sheet.total) == (kind, 2, 2, 3)


def test_a_shard_that_can_not_be_decoded_is_kept_with_its_fault(backup: SmallBackup) -> None:
    good, junk = backup.sheets()[0], replace(backup.sheets()[1], data=b"junk")

    found = codes_in(SHARD, [good, junk])

    assert [(sheet.number, sheet.fault) for sheet in found.sheets] == [
        (1, "another_backup"),
        (None, "not_read"),
    ]
    assert {sheet.backup_id for sheet in found.sheets} == {backup.original.fingerprint[:16]}


def test_the_signature_alone_is_no_shard() -> None:
    found = codes_in(PAGE, [signature_of(ONE)])

    (item,) = after(found).files
    assert (found.codes, found.page_codes, found.documents) == (1, 0, ())
    assert found.signatures == {ONE}
    assert not item.is_shard


def test_the_codes_themselves_are_not_shown_when_something_is_printed() -> None:
    assert "part" not in repr(codes_in(PAGE, codes_of(ONE, 0)))


def test_the_files_that_are_expected_wait_in_their_order() -> None:
    read = after(Expected((OTHER, PAGE, OTHER)), Expected((SHARD,), as_shards=True))

    assert read.files == (ReadFile(OTHER), ReadFile(PAGE), ReadFile(SHARD, as_shard=True))
    assert {item.state for item in read.files} == {"waiting"}


def test_a_batch_keeps_previous_results_and_appends_only_new_paths() -> None:
    found = FileCodes(SHARD, codes=2)
    before = after(Began(PAGE), Expected((SHARD,), as_shards=True), found)
    more = Path("more.pdf")

    read = before.after(Expected((OTHER, SHARD, PAGE, OTHER, more)))

    assert read.files == (
        ReadFile(PAGE, state="reading"),
        ReadFile(SHARD, state="read", found=found),
        ReadFile(OTHER),
        ReadFile(more),
    )
    assert before.files[1].as_shard
    assert read.found_in(SHARD) is found
    assert not read.told


def test_a_file_is_read_in_its_place() -> None:
    codes = FileCodes(PAGE, codes=9)
    expected = after(Expected((PAGE, OTHER)))

    began = expected.after(Began(PAGE))
    read = began.after(codes)

    assert states(began) == [(PAGE, "reading"), (OTHER, "waiting")]
    assert states(read) == [(PAGE, "read"), (OTHER, "waiting")]
    assert read.found_in(PAGE) is codes


def test_what_was_found_stays_while_a_file_is_read_again() -> None:
    codes = FileCodes(PAGE, codes=9)

    again = after(Began(PAGE), codes, Expected((PAGE,)))
    assert states(again) == [(PAGE, "read")]
    again = again.after(Began(PAGE))

    assert states(again) == [(PAGE, "reading")]
    assert again.found_in(PAGE) is codes


def test_what_is_found_the_second_time_takes_the_place_of_the_first() -> None:
    better = FileCodes(PAGE, codes=9)

    read = after(FileCodes(PAGE, codes=7), Began(PAGE), better)

    assert [item.found for item in read.files] == [better]


def test_a_file_of_a_folder_comes_when_its_reading_begins() -> None:
    read = after(Expected(()), Began(PAGE), FileCodes(PAGE), Began(OTHER))

    assert states(read) == [(PAGE, "read"), (OTHER, "reading")]


def test_a_shard_that_was_loaded_on_its_own_stays_one_while_it_is_read() -> None:
    read = after(
        Expected((SHARD,), as_shards=True), Began(SHARD), FileCodes(SHARD, fault="no_sheet")
    )

    assert [(item.as_shard, item.is_shard) for item in read.files] == [(True, True)]


@pytest.mark.parametrize(
    ("documents", "sheets", "is_shard"),
    [
        ((), (A_SHARD,), True),
        ((DocumentCodes(ONE, 9, frozenset({0})),), (A_SHARD,), False),
        ((), (), False),
    ],
    ids=["only a shard", "a page and a shard", "nothing"],
)
def test_a_file_among_the_pages_is_a_shard_only_with_nothing_else_in_it(
    documents: tuple[DocumentCodes, ...], sheets: tuple[CheckedSheet, ...], is_shard: bool
) -> None:
    (item,) = after(FileCodes(PAGE, 1, documents, sheets)).files

    assert item.is_shard is is_shard


@pytest.mark.parametrize("named", [True, False], ids=["a file", "in a folder"])
def test_a_page_that_was_loaded_as_a_shard_before_is_a_page_from_then_on(named: bool) -> None:
    mistake = after(Expected((PAGE,), as_shards=True), Began(PAGE), FileCodes(PAGE, 9))
    assert mistake.files[0].as_shard

    read = mistake.after(Expected((PAGE,) if named else ())).after(Began(PAGE))
    read = read.after(FileCodes(PAGE, 9)).after(PagesRead())
    again = read.after(Expected((PAGE,), as_shards=True)).after(Began(PAGE))

    assert [(item.file, item.as_shard) for item in read.files] == [(PAGE, False)]
    assert read.with_shards([]).files == read.files
    # It is among the pages, so it stays one when it is loaded as a shard as well.
    assert not again.files[0].as_shard


def test_nothing_is_found_in_a_file_before_it_was_read() -> None:
    read = after(Expected((PAGE,)), Began(PAGE))

    assert read.found_in(PAGE) is None
    assert read.found_in(OTHER) is None


def test_a_page_that_is_no_longer_there_is_forgotten_when_all_were_read() -> None:
    before = after(Expected(()), FileCodes(PAGE), FileCodes(OTHER), PagesRead())
    before = before.after(Expected((SHARD,), as_shards=True)).after(FileCodes(SHARD))

    again = before.after(Expected(())).after(Began(OTHER)).after(FileCodes(OTHER))

    assert [item.file for item in again.files] == [PAGE, OTHER, SHARD]
    assert not again.pages_known
    done = again.after(PagesRead())
    assert [item.file for item in done.files] == [OTHER, SHARD]
    assert done.pages_known


def test_pages_that_nobody_had_to_read_again_stay() -> None:
    before = after(Expected((PAGE,)), FileCodes(PAGE), PagesRead())

    again = before.after(Expected((PAGE,))).after(PagesRead())

    assert again.files == before.files


def test_only_shards_that_are_no_longer_loaded_are_forgotten() -> None:
    gone = Path("gone.jpg")
    read = after(
        FileCodes(PAGE, 1, sheets=(A_SHARD,)),
        Expected((SHARD, gone), as_shards=True),
        FileCodes(SHARD),
        FileCodes(gone),
    )

    kept = read.with_shards([SHARD])

    assert [item.file for item in kept.files] == [PAGE, SHARD]
    assert kept.found_in(gone) is None
    assert [item.file for item in read.with_shards([]).files] == [PAGE]
