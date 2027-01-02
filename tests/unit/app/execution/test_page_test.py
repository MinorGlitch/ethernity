"""Test one scanned page: what it is, whether it is of this backup, and whether all codes read."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator, Sequence
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from ethernity.app.desk.execution.progress import KeyTest
from ethernity.app.desk.execution.recovery_check import (
    GeneratedRecoveryCheckError,
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryPassphraseRefused,
    check_generated_recovery,
    explain_failed_check,
)
from ethernity.app.desk.opening.scanned_files import ScannedFiles
from ethernity.app.desk.printing.page_test import PageTest, check_page
from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.crypto.sharding import decode_shard_payload, encode_shard_payload
from ethernity.encoding.framing import encode_frame
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_scan, scan_store
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.qr.codec import qr_bytes
from tests import TEST_ROOT
from tests.support.counting import count_scans

pytestmark = pytest.mark.slow

_FIXTURES = TEST_ROOT / "fixtures"
_GOLDEN = _FIXTURES / "v1_0/golden/base64"
_SMALL = _GOLDEN / "sharded_embedded/backup"
_CHAIN = _FIXTURES / "v1_2/extension_golden/raw/large_raw_two_extension_chain/chain"
# Its ten pages have 6, 9, 9, 9, 9, 9, 9, 9, 9 and 4 codes. The last one is the signature.
_LONG = _CHAIN / "qr_document.pdf"
# It has no codes.
_GUIDE = _CHAIN / "recovery_document.pdf"
_UPDATE = _CHAIN / "extensions/01/qr_document-01-67281d951145f2e5.pdf"
_SIGNING = _GOLDEN / "sharded_signing_sharded/backup"
_RAW_SIGNING = _FIXTURES / "v1_0/golden/raw/sharded_signing_sharded/backup"
# Full fingerprints from the released fixtures.
_FINGERPRINTS = {
    _CHAIN: "9eddfa8d7936a0b4276ab8ef7b2f8834a45aac9a15e935d51a00df8c21ce43f5",
    _UPDATE: "67281d951145f2e554829331add942e553a1d57d92bebda0d6e412cd86c8a813",
    _SMALL: "0522006797413275e7c272fdee459c211fc9dcf3468b7485ff2679c4c4c2d1aa",
    _SIGNING: "d7f460c1b2974b4e197c994e6545e4bde6a8148b0092d0910bc1cacf92b426f5",
}


def _sheets(folder: Path) -> tuple[Path, ...]:
    return tuple(sorted(folder.glob("shard-*.pdf")))


def _request(folder: Path = _CHAIN) -> GeneratedRecoveryCheckRequest:
    """What the result of a backup gives to the test."""

    return GeneratedRecoveryCheckRequest(
        (folder / "qr_document.pdf", *_sheets(folder)),
        expected_head_doc_hash=_FINGERPRINTS[folder],
    )


def _scan(folder: Path, *pages: tuple[Path, int]) -> Path:
    """A scan of these pages, each a PDF and a number that counts from 1."""

    writer = PdfWriter()
    readers = {source: PdfReader(source) for source in {source for source, _ in pages}}
    for source, number in pages:
        writer.add_page(readers[source].pages[number - 1])
    path = folder / "scan.pdf"
    writer.write(path)
    return path


def _photo(folder: Path, number: int, codes: slice, source: Path = _LONG) -> Path:
    """A photo of a page on which only these codes are sharp."""

    pictures = [picture.data for picture in PdfReader(source).pages[number - 1].images][codes]
    return _picture(folder / "photo.png", pictures)


def _strip_of_codes(codes: Sequence[bytes]) -> Image.Image:
    images = [Image.open(BytesIO(code)).convert("RGB") for code in codes]
    side = max(max(image.size) for image in images) + 40
    photo = Image.new("RGB", (side * len(images), side), "white")
    for place, image in enumerate(images):
        photo.paste(image, (place * side + 20, 20))
    return photo


def _picture(path: Path, codes: Sequence[bytes]) -> Path:
    _strip_of_codes(codes).save(path)
    return path


@pytest.fixture
def closed(tmp_path: Path) -> Iterator[Path]:
    """A backup in a folder that nobody can look into."""

    folder = tmp_path / "closed"
    folder.mkdir()
    backup = Path(shutil.copy(_LONG, folder / "backup.pdf"))
    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("nothing is closed to this user")
        yield backup
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize(
    ("pages", "words"),
    [
        (((_LONG, 2), (_LONG, 3), (_GUIDE, 1)), "One more page of the scan has no code"),
        (((_LONG, 2), (_GUIDE, 1), (_LONG, 3), (_GUIDE, 1)), "2 more pages of the scan have no"),
        # Several pages of another backup are one paper.
        (((_LONG, 2), (_SMALL / "qr_document.pdf", 1), (_GUIDE, 1)), None),
    ],
)
def test_pages_of_a_scan_without_a_code_are_counted(
    tmp_path: Path, pages: tuple[tuple[Path, int], ...], words: str | None
) -> None:
    """Whether they are blank backs or pages that did not read, nobody can tell."""

    answer = check_page(_scan(tmp_path, *pages), _request())
    assert ("more page" in answer.detail) == (words is not None)
    assert words is None or words in answer.detail
    without = check_page(
        _scan(tmp_path, *(page for page in pages if page[0] != _GUIDE)), _request()
    )
    assert (answer.passed, answer.title, answer.pages) == (
        without.passed,
        without.title,
        without.pages,
    )


def test_a_page_that_is_in_a_scan_twice_is_one_page(tmp_path: Path) -> None:
    answer = check_page(_scan(tmp_path, (_LONG, 2), (_LONG, 2)), _request())
    assert (answer.passed, answer.title) == (True, "This page is good")
    assert answer.detail == (
        "It belongs to this backup. "
        "One more page of the scan has no code that could be read, or is there twice."
    )
    assert _lines(answer) == [("Backup, page 2 of 10", "All 9 codes read", "done")]


def _blurred_scan(folder: Path, numbers: Sequence[int], blurred: Sequence[int]) -> Path:
    """A scan of pages of the long backup. On those that are ``blurred`` one code is missing."""

    pages = PdfReader(_LONG).pages
    photos = []
    for number in numbers:
        codes = [picture.data for picture in pages[number - 1].images]
        photos.append(_strip_of_codes(codes[1:] if number in blurred else codes))
    path = folder / "photos.pdf"
    photos[0].save(path, save_all=True, append_images=photos[1:])
    return path


def _lines(test: PageTest) -> list[tuple[str, str, str | None]]:
    return [(line.text, line.detail, line.state) for line in test.pages]


def test_a_page_of_the_backup_is_named_and_has_all_its_codes(tmp_path: Path) -> None:
    answer = check_page(_scan(tmp_path, (_LONG, 10)), _request())
    assert (answer.passed, answer.title) == (True, "This page is good")
    assert "belongs to this backup" in answer.detail
    assert _lines(answer) == [("Backup, page 10 of 10", "All 4 codes read", "done")]


@pytest.mark.parametrize(
    ("number", "codes", "count", "words"),
    [
        (2, slice(0, 8), 9, "8 of 9 codes read"),
        (2, slice(1, 9), 9, "8 of 9 codes read"),
        (10, slice(3, 4), 4, "1 of 4 codes read"),
    ],
)
def test_a_code_that_does_not_read_is_missed_also_at_the_edge_of_a_page(
    tmp_path: Path, number: int, codes: slice, count: int, words: str
) -> None:
    """The codes that were read are known by their place on the page."""

    answer = check_page(_photo(tmp_path, number, codes), _request())
    assert (answer.passed, answer.title) == (False, "This page is not good yet")
    assert "Scan it again" in answer.detail
    assert _lines(answer) == [(f"Backup, page {number} of 10", words, "failed")]
    (paper,) = answer.papers
    assert (paper.kind, paper.number, paper.total) == ("backup", number, 10)
    assert (paper.codes, paper.fault) == (count, None)
    assert paper.read == frozenset(range(codes.start, codes.stop))


def test_a_sheet_says_which_one_it_is(tmp_path: Path) -> None:
    answer = check_page(_scan(tmp_path, (_sheets(_SMALL)[1], 1)), _request(_SMALL))
    assert (answer.passed, answer.title) == (True, "This shard is good")
    assert _lines(answer) == [("Shard 2 of 3", "Its code reads", "done")]


def test_a_sheet_for_the_signing_key_is_told_from_the_others(tmp_path: Path) -> None:
    (sheet,) = _SIGNING.glob("signing-key-shard-*-1-of-*.pdf")
    answer = check_page(_scan(tmp_path, (sheet, 1)), _request(_SIGNING))
    assert answer.passed
    assert answer.pages[0].text.startswith("Signing-key shard 1 of ")


def test_a_shard_of_another_backup_is_told_with_its_id(tmp_path: Path) -> None:
    answer = check_page(_scan(tmp_path, (_sheets(_SMALL)[0], 1)), _request())
    assert (answer.passed, answer.title) == (False, "This shard is not of the new PDFs")
    assert [(line.detail, line.state) for line in answer.pages] == [
        ("Its ID is 0522006797413275", "failed")
    ]


def test_without_a_fingerprint_the_saved_pdfs_tell_which_backup_it_is(tmp_path: Path) -> None:
    request = replace(_request(), expected_head_doc_hash=None)
    own = check_page(_scan(tmp_path, (_LONG, 1), (_sheets(_CHAIN)[0], 1)), request)
    assert (own.passed, own.title) == (True, "All 2 are good")
    assert own.detail == "They belong to this backup."
    other = check_page(
        _scan(tmp_path, (_SMALL / "qr_document.pdf", 1), (_sheets(_SMALL)[0], 1)), request
    )
    assert (other.passed, other.title) == (False, "Not all of this is of the new PDFs")
    assert [(line.detail, line.state) for line in other.pages] == [
        ("Its ID is 0522006797413275", "failed")
    ] * 2


def test_an_update_has_its_own_pages_and_the_sheets_of_the_first_backup(tmp_path: Path) -> None:
    request = GeneratedRecoveryCheckRequest(
        (_UPDATE, *_sheets(_CHAIN)[:2]),
        expected_head_doc_hash=_FINGERPRINTS[_UPDATE],
        base_inputs=RecoveryInputs(source_paths=(_LONG,)),
    )
    answer = check_page(_scan(tmp_path, (_UPDATE, 6), (_sheets(_CHAIN)[2], 1)), request)
    assert (answer.passed, answer.title) == (True, "All 2 are good")
    assert [line.text for line in answer.pages] == ["Update, page 6 of 6", "Shard 3 of 3"]
    assert not check_page(_scan(tmp_path, (_LONG, 1)), request).passed


def test_of_many_pages_those_that_are_not_good_come_first(tmp_path: Path) -> None:
    pages = [(_LONG, number) for number in range(1, 11)]
    answer = check_page(_scan(tmp_path, *pages, (_SMALL / "qr_document.pdf", 1)), _request())
    assert not answer.passed
    assert _lines(answer) == [
        ("Backup page", "Its ID is 0522006797413275", "failed"),
        ("10 others are good", "All codes read", "done"),
    ]
    assert len(answer.papers) == 11


def test_eight_good_pages_are_each_named_with_all_their_codes(tmp_path: Path) -> None:
    answer = check_page(_blurred_scan(tmp_path, range(1, 9), ()), _request())
    assert (answer.passed, len(answer.papers)) == (True, 8)
    assert _lines(answer) == [
        ("Backup, page 1 of 10", "All 6 codes read", "done"),
        *((f"Backup, page {number} of 10", "All 9 codes read", "done") for number in range(2, 9)),
    ]


@pytest.mark.parametrize(
    ("bad", "last"),
    [
        pytest.param(
            0,
            [
                ("Backup, page 7 of 10", "All 9 codes read", "done"),
                ("2 more pages", "All their codes read", "done"),
            ],
            id="all-good",
        ),
        pytest.param(
            9,
            [
                ("Backup, page 7 of 10", "8 of 9 codes read", "failed"),
                ("2 more pages", "Not good yet", "failed"),
            ],
            id="all-bad",
        ),
        pytest.param(
            8,
            [
                ("2 more pages", "Not good yet", "failed"),
                ("1 other is good", "All codes read", "done"),
            ],
            id="one-good",
        ),
    ],
)
def test_there_are_never_more_than_eight_lines(
    tmp_path: Path, bad: int, last: list[tuple[str, str, str]]
) -> None:
    scan = _blurred_scan(tmp_path, range(1, 10), range(1, bad + 1))
    answer = check_page(scan, _request())
    lines = _lines(answer)
    assert (answer.passed, len(answer.papers), len(lines)) == (not bad, 9, 8)
    assert (lines[0][0], lines[-2:]) == ("Backup, page 1 of 10", last)


def test_codes_of_another_backup_are_one_paper_without_a_number(tmp_path: Path) -> None:
    answer = check_page(_scan(tmp_path, (_LONG, 1), (_LONG, 2)), _request(_SMALL))
    assert (answer.passed, answer.title) == (False, "This page is not of the new PDFs")
    (paper,) = answer.papers
    assert (paper.fault, paper.number, paper.codes, len(paper.read)) == ("another", None, 15, 15)


def test_the_papers_stand_in_the_order_of_the_backup_and_of_its_sheets(tmp_path: Path) -> None:
    signing = next((_GOLDEN / "sharded_signing_sharded/backup").glob("signing-key-shard-*-1-of-*"))
    sheets = [(sheet, 1) for sheet in reversed(_sheets(_CHAIN))]
    scan = _scan(tmp_path, *sheets, (signing, 1), (_LONG, 3), (_LONG, 2))
    papers = check_page(scan, _request()).papers
    assert [(paper.kind, paper.number) for paper in papers] == [
        ("backup", 2),
        ("backup", 3),
        *(("sheet", number) for number in range(1, len(sheets) + 1)),
        ("signing_sheet", 1),
    ]


def test_paper_of_another_backup_comes_after_that_of_this_one(tmp_path: Path) -> None:
    """Whichever of the two has the lower ID."""

    # The ID of the last signing-key shard is lower than that of the shard it comes after.
    for own, other, signer in (
        (_SIGNING, _SMALL, _SIGNING),
        (_SMALL, _SIGNING, _SIGNING),
        (_SMALL, _CHAIN, _RAW_SIGNING),
    ):
        (signing,) = signer.glob("signing-key-shard-*-1-of-*.pdf")
        pages = [(folder / "qr_document.pdf", 1) for folder in (other, own)]
        sheets = [(_sheets(folder)[0], 1) for folder in (other, own)]
        papers = check_page(_scan(tmp_path, *pages, *sheets, (signing, 1)), _request(own)).papers
        own_signing = [("signing_sheet", None)] if own == _SIGNING else []
        assert [(paper.kind, paper.fault) for paper in papers] == [
            ("backup", None),
            ("sheet", None),
            *own_signing,
            ("backup", "another"),
            ("sheet", "another"),
            *([] if own_signing else [("signing_sheet", "another")]),
        ]


def _changed_shard() -> bytes:
    """The code of a shard of the small backup that is not as it was printed."""

    (frame,) = frames_from_scan([str(_sheets(_SMALL)[0])])
    payload = decode_shard_payload(frame.data)
    changed = replace(payload, share=bytes(len(payload.share)))
    return qr_bytes(encode_frame(replace(frame, data=encode_shard_payload(changed))))


def test_a_damaged_sheet_comes_before_the_paper_of_another_backup(tmp_path: Path) -> None:
    """A page and a shard of the other one."""

    others = [
        PdfReader(source).pages[0].images[0].data
        for source in (_CHAIN / "qr_document.pdf", _sheets(_CHAIN)[0])
    ]
    own = PdfReader(_SMALL / "qr_document.pdf").pages[0].images[0].data
    photo = _picture(tmp_path / "photo.png", [*others, _changed_shard(), own])
    papers = check_page(photo, _request(_SMALL)).papers
    assert [(paper.kind, paper.fault) for paper in papers] == [
        ("backup", None),
        ("sheet", "damaged"),
        ("backup", "another"),
        ("sheet", "another"),
    ]


def test_a_sheet_with_a_changed_code_is_not_good(tmp_path: Path) -> None:
    answer = check_page(_picture(tmp_path / "photo.png", [_changed_shard()]), _request(_SMALL))
    assert (answer.passed, answer.title) == (False, "This shard is not good yet")
    assert _lines(answer)[0][0] == "Damaged shard"


def test_a_file_without_codes_of_a_backup_says_what_to_choose(tmp_path: Path) -> None:
    request = _request(_SMALL)
    guide = check_page(_scan(tmp_path, (_SMALL / "recovery_document.pdf", 1)), request)
    assert (guide.passed, guide.title) == (False, "No codes found")
    foreign = check_page(_picture(tmp_path / "other.png", [qr_bytes(b"https://a.test")]), request)
    assert (foreign.passed, foreign.title) == (False, "These codes are not of a backup")
    letter = tmp_path / "letter.txt"
    letter.write_text("Dear Ann", encoding="utf-8")
    unreadable = check_page(letter, request)
    assert unreadable.title == "This file can't be read"
    assert str(tmp_path) not in repr((guide, foreign, unreadable))


def test_a_code_of_something_else_on_a_good_page_does_no_harm(tmp_path: Path) -> None:
    (page,) = PdfReader(_sheets(_SMALL)[0]).pages
    codes = [page.images[0].data, qr_bytes(b"https://a.test")]
    assert check_page(_picture(tmp_path / "photo.png", codes), _request(_SMALL)).passed


def test_a_new_pdf_itself_is_no_scan() -> None:
    answer = check_page(_LONG, _request())
    assert (answer.passed, answer.title) == (False, "This is one of the new PDFs")


@pytest.mark.parametrize("source", [_LONG, _sheets(_CHAIN)[0]], ids=["backup", "sheet"])
def test_a_copy_of_a_new_pdf_is_not_taken_for_a_printed_page(tmp_path: Path, source: Path) -> None:
    copy = Path(shutil.copy(source, tmp_path / "my scan.pdf"))
    answer = check_page(copy, _request())
    assert (answer.passed, answer.title) == (False, "This is a copy of a new PDF")
    assert "Print a page of it" in answer.detail


def test_with_only_the_signature_read_a_new_pdf_without_codes_is_not_blamed_on_the_page(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.write(empty)
    request = replace(_request(), documents=(empty,))
    answer = check_page(_photo(tmp_path, 10, slice(3, 4)), request)
    assert (answer.passed, answer.title) == (False, "The page can't be compared")


@pytest.mark.parametrize("source", [_LONG, _sheets(_CHAIN)[0]])
def test_without_a_fingerprint_both_pages_and_shards_need_the_saved_pdfs(
    tmp_path: Path, source: Path
) -> None:
    gone = GeneratedRecoveryCheckRequest((tmp_path / "gone.pdf", tmp_path / "gone-1.pdf"))
    answer = check_page(_scan(tmp_path, (source, 1)), gone)
    assert (answer.passed, answer.title) == (False, "The page can't be compared")


def test_a_known_id_identifies_a_shard_but_cannot_supply_the_page_layout(tmp_path: Path) -> None:
    gone = replace(_request(), documents=(tmp_path / "gone.pdf", tmp_path / "gone-1.pdf"))
    shard = check_page(_scan(tmp_path, (_sheets(_CHAIN)[0], 1)), gone)
    assert shard.passed and shard.detail == "It belongs to this backup."

    page = check_page(_scan(tmp_path, (_LONG, 1)), gone)
    assert (page.passed, page.title) == (False, "The page can't be compared")


def test_new_pdfs_without_access_are_not_blamed_on_the_page(tmp_path: Path, closed: Path) -> None:
    answer = check_page(_scan(tmp_path, (_LONG, 1)), GeneratedRecoveryCheckRequest((closed,)))
    assert (answer.passed, answer.title) == (False, "The page can't be compared")
    assert "Is the drive still connected?" in answer.detail


def test_a_scan_that_is_gone_or_has_no_access_is_not_to_be_scanned_again(
    tmp_path: Path, closed: Path
) -> None:
    for scan in (tmp_path / "gone.png", closed):
        answer = check_page(scan, _request())
        assert (answer.passed, answer.title) == (False, "This file can't be opened")
        assert "scan" not in answer.detail


def test_a_page_test_can_be_stopped(tmp_path: Path) -> None:
    control = ExecutionControl()
    control.request_cancel()
    with execution_session(control), pytest.raises(OperationCancelled):
        check_page(_scan(tmp_path, (_LONG, 1)), _request())


# The test of all PDFs


def test_a_damaged_sheet_is_never_told_and_fails_the_same_with_and_without_a_listener(
    tmp_path: Path,
) -> None:
    first, second, _ = _sheets(_SMALL)
    (frame,) = frames_from_scan([str(second)])
    payload = decode_shard_payload(frame.data)
    changed = replace(payload, share=bytes(len(payload.share)))
    code = qr_bytes(encode_frame(replace(frame, data=encode_shard_payload(changed))))
    damaged = _picture(tmp_path / "damaged.png", [code])
    request = GeneratedRecoveryCheckRequest((_SMALL / "qr_document.pdf", first, damaged))
    told: list[KeyTest] = []
    with pytest.raises(ValueError) as heard:
        check_generated_recovery(request, tell=told.append)
    alone = _failure(request)
    assert told == []
    assert (type(heard.value), str(heard.value)) == (type(alone), str(alone))


def test_both_tests_scan_every_file_afresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the desk keeps of the files that it has scanned says nothing about them now."""

    request, scans = _request(_SMALL), count_scans(monkeypatch)
    page = _scan(tmp_path, (_SMALL / "qr_document.pdf", 1))
    names = {path.name for path in request.documents}
    kept = ScannedFiles()
    with scan_store(kept):
        frames_from_scan([str(path) for path in (*request.documents, page)])
        before = scans.counts
        told: list[KeyTest] = []
        result = check_generated_recovery(request, tell=told.append)
        assert result == check_generated_recovery(request)
        assert scans.counts == {name: count + 2 * (name in names) for name, count in before.items()}
        for _ in range(2):
            assert check_page(page, request).passed
        assert scans.counts[page.name] == before[page.name] + 2
    assert told == [
        KeyTest((1,)),
        KeyTest((1, 2)),
        KeyTest((1, 2), key_is_back=True),
        KeyTest((1, 2), key_is_back=True, backup_is_open=True),
    ]
    assert (len(result.files), sum(size for _, size in result.files)) == (
        result.file_count,
        result.total_bytes,
    )


# Why it failed


def _failure(request: GeneratedRecoveryCheckRequest) -> Exception:
    with pytest.raises(ValueError) as failed:
        check_generated_recovery(request)
    return failed.value


def test_too_few_sheets_are_told_with_the_number_that_it_takes() -> None:
    request = GeneratedRecoveryCheckRequest((_SMALL / "qr_document.pdf", _sheets(_SMALL)[0]))
    error = _failure(request)
    assert isinstance(error, GeneratedRecoveryCheckError)
    failed = explain_failed_check(error, request)
    assert failed.words.startswith("It takes 2 shards to open the backup")
    assert failed.detail == str(error) != failed.words
    assert not failed.not_tested


def test_pdfs_that_are_gone_are_named(tmp_path: Path) -> None:
    whole = _request(_SMALL).documents
    one = replace(_request(_SMALL), documents=(*whole, tmp_path / "shard[3].pdf"))
    failed = explain_failed_check(_failure(one), one)
    assert "shard[3].pdf can't be read any more" in failed.words and failed.not_tested
    two = replace(one, documents=(*one.documents, tmp_path / "x.pdf"))
    assert (
        "2 of the PDFs can't be read any more" in explain_failed_check(ValueError("x"), two).words
    )
    earlier = replace(
        _request(_SMALL), base_inputs=RecoveryInputs(source_paths=(tmp_path / "old.pdf",))
    )
    failed = explain_failed_check(ValueError("x"), earlier)
    assert "before this update" in failed.words and failed.not_tested


def test_pdfs_without_access_are_told_like_those_that_are_gone(closed: Path) -> None:
    error = PermissionError(13, "Permission denied")
    new = explain_failed_check(error, GeneratedRecoveryCheckRequest((closed,)))
    assert new.words == "backup.pdf can't be read any more. Is the drive still connected?"
    earlier = replace(_request(_SMALL), base_inputs=RecoveryInputs(source_paths=(closed,)))
    assert "before this update" in explain_failed_check(error, earlier).words


@pytest.mark.parametrize(
    "request_",
    [
        GeneratedRecoveryCheckRequest((_GOLDEN / "file_no_shard/backup/qr_document.pdf",)),
        GeneratedRecoveryCheckRequest(
            (_UPDATE,), base_inputs=RecoveryInputs(source_paths=(_LONG,))
        ),
    ],
    ids=["backup", "update"],
)
def test_a_wrong_passphrase_is_told_from_broken_pdfs(
    request_: GeneratedRecoveryCheckRequest,
) -> None:
    request = replace(request_, passphrase="plum orbit")
    error = _failure(request)
    assert isinstance(error, GeneratedRecoveryPassphraseRefused)
    assert "passphrase" in explain_failed_check(error, request).words


def test_another_version_than_the_saved_one_is_told() -> None:
    request = replace(_request(_SMALL), expected_head_doc_hash="ab" * 32)
    assert "another version" in explain_failed_check(_failure(request), request).words


def test_an_error_of_the_disk_does_not_blame_the_pdfs() -> None:
    failed = explain_failed_check(OSError("No space left on device"), _request(_SMALL))
    assert "says nothing about the PDFs" in failed.words and failed.not_tested
    assert failed.detail == "No space left on device"


@pytest.mark.parametrize("error", [EOFError("odd"), ValueError("plum orbit is wrong"), None])
def test_what_nobody_meant_to_show_is_left_out(error: Exception | None) -> None:
    failed = explain_failed_check(error, typed="plum orbit")
    assert failed.detail is None
    assert failed.words == "The backup can't be opened with these PDFs."
    assert not failed.not_tested
