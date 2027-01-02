"""Which pages and shards the reader accepts, retries or names as a problem."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.encoding.framing import encode_frame
from tests.support.backups import PASSPHRASE, SmallBackup, small_backup, write_codes
from tests.support.counting import CountedScans, write_picture
from tests.unit.app.opening.backups import load, read, snapshot_of


@pytest.fixture(scope="module")
def backup() -> SmallBackup:
    return small_backup()


@pytest.fixture
def exported(backup: SmallBackup, tmp_path: Path) -> BackupSource:
    return BackupSource("export", (write_codes(tmp_path / "pages.txt", backup.signed),))


def test_a_missing_page_can_be_added_without_rescanning_the_others(
    pictures: tuple[Path, ...], scans: CountedScans
) -> None:
    opened = load(BackupSource("files", pictures[1:]))
    problem = snapshot_of(opened).problem
    assert problem is not None
    assert problem.words == "Some pages are missing"
    assert problem.detail == "2 of 3 codes found. The backup needs every page."
    # No design prints one code per page, so the missing page number is unknown.
    asked = opened.papers("problem").asked
    assert asked is not None and asked.button == "Add the missing pages"

    opened.add_pages(pictures[:1])
    assert read(opened).phase == "locked"
    assert scans.counts == {path.name: 1 for path in pictures}
    assert {paper.file for paper in opened.papers("locked").papers} == set(pictures)


def test_only_unchanged_shards_are_reused(
    backup: SmallBackup, exported: BackupSource, tmp_path: Path
) -> None:
    sheets = backup.sheets(needed=3, total=3)
    one, two = (write_codes(tmp_path / f"{n}.txt", [sheets[n - 1]]) for n in (1, 2))
    opened = load(exported, None, one)
    original = opened.reading().read_before.found_in(one)
    assert original is not None

    opened.add_sheets([two])
    found = read(opened)
    assert opened.reading().read_before.found_in(one) is original
    assert [(sheet.file, sheet.fits) for sheet in found.sheets] == [(one, True), (two, True)]
    assert found.needs == "1 more shard needed: 3"

    write_codes(one, sheets[2:])
    two.unlink()
    assert [(sheet.file, sheet.number, sheet.fault) for sheet in read(opened).sheets] == [
        (one, 3, None),
        (two, None, "not_opened"),
    ]


def test_a_repaired_shard_can_complete_the_quorum(
    backup: SmallBackup, exported: BackupSource, tmp_path: Path
) -> None:
    sheets = backup.sheets()
    first = tmp_path / "one.txt"
    first.write_text("to be or not to be\n", encoding="utf-8")
    opened = load(exported, None, first)
    assert snapshot_of(opened).sheets[0].fault == "not_read"

    write_codes(first, sheets[:1])
    opened.add_sheets([write_codes(tmp_path / "two.txt", sheets[1:2])])
    assert read(opened).phase == "open"


@pytest.mark.usefixtures("scans")
def test_unusable_shards_name_their_files_and_leave_the_backup_locked(
    exported: BackupSource, blank: Path, tmp_path: Path
) -> None:
    gone, broken = tmp_path / "gone.png", tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")
    found = snapshot_of(load(exported, None, gone, blank, broken))

    assert found.phase == "locked"
    assert found.sheet_count("passphrase") is None
    assert {sheet.file: (sheet.fault, sheet.words) for sheet in found.sheets} == {
        gone: ("not_opened", "This file can't be opened"),
        blank: ("no_sheet", "No shard in it"),
        broken: ("not_read", "This shard can't be read"),
    }


def test_rejected_shards_do_not_hide_the_usable_set(
    backup: SmallBackup, exported: BackupSource, tmp_path: Path
) -> None:
    right = write_codes(tmp_path / "right.txt", backup.sheets(needed=3, total=5)[:2])
    old = write_codes(tmp_path / "old.txt", backup.sheets()[:1])
    wrong = write_codes(tmp_path / "wrong.txt", small_backup(seed=b"o" * 32).sheets()[:1])
    changed = write_codes(tmp_path / "changed.txt", [backup.changed_sheet()])

    found = snapshot_of(load(exported, None, right, old, wrong, changed))
    assert found.phase == "locked"
    count = found.sheet_count("passphrase")
    assert count is not None and count.loaded == (1, 2) and count.missing == 1
    assert {sheet.file: sheet.fault for sheet in found.sheets if not sheet.fits} == {
        old: "another_set",
        wrong: "another_backup",
        changed: "not_verified",
    }


@pytest.mark.parametrize("by_passphrase", [True, False], ids=["passphrase", "shards"])
def test_unlocking_begins_only_with_a_passphrase_or_checked_quorum(
    backup: SmallBackup, exported: BackupSource, tmp_path: Path, by_passphrase: bool
) -> None:
    opened = OpenBackup()
    opened.load(exported)
    if by_passphrase:
        opened.use_passphrase(PASSPHRASE)
    else:
        first, second, _ = backup.sheets()
        opened.add_sheets([write_codes(tmp_path / "first.txt", [first])])
        assert read(opened).phase == "locked"
        assert not opened.papers("reading").unlocking
        opened.add_sheets([write_codes(tmp_path / "second.txt", [second])])

    # The worker has finished but the screen has not taken its result yet.
    result = read_backup(replace(opened.reading(), tell=opened.note))
    papers = opened.papers("reading")
    assert papers.unlocking
    if not by_passphrase:
        assert [paper.tone for paper in papers.papers] == ["good", "good"]
    assert result.phase == "open"


def problem_of(source: BackupSource) -> tuple[str, str]:
    problem = snapshot_of(load(source)).problem
    assert problem is not None
    return problem.code, problem.detail


def test_a_file_that_was_cut_off_stops_the_real_worker(
    pictures: tuple[Path, ...], tmp_path: Path
) -> None:
    cut_off = tmp_path / "cut-off.png"
    cut_off.write_bytes(pictures[0].read_bytes()[:60])
    opened = load(BackupSource("files", (pictures[1], cut_off, pictures[2])))

    problem = snapshot_of(opened).problem
    assert problem is not None and problem.code == "SOURCE_UNREADABLE"
    assert (
        problem.detail == "cut-off.png can't be read. It may be damaged, or not be a scan at all."
    )
    read_before = opened.reading().read_before
    assert read_before.found_in(pictures[1]) is not None
    assert read_before.found_in(pictures[2]) is None


@pytest.mark.usefixtures("scans")
def test_a_photo_without_codes_is_no_page_of_a_backup(
    pictures: tuple[Path, ...], blank: Path
) -> None:
    assert problem_of(BackupSource("files", (*pictures[1:], blank))) == (
        "SOURCE_WITHOUT_CODES",
        "No codes were found in blank.png. "
        "Open the pages without it, or with a sharper photo of it.",
    )


@pytest.mark.parametrize("name", ["page-0.png", "zz-notes.pdf"])
def test_a_broken_file_in_a_folder_is_named_without_the_folder(
    pages: Path, scans: CountedScans, name: str
) -> None:
    broken = pages / name
    broken.write_bytes(b"%PDF-1.4 and nothing else" if name.endswith(".pdf") else b"no picture")
    code, detail = problem_of(BackupSource("folder", (pages,)))
    assert code == "SOURCE_UNREADABLE"
    assert detail.startswith(f"{name} can't be read.")
    assert str(pages) not in detail
    assert scans.files == [path for path in sorted(pages.iterdir()) if path <= broken]


@pytest.mark.usefixtures("scans")
def test_a_foreign_code_is_ignored_in_a_folder_but_refused_in_an_explicit_file(
    backup: SmallBackup, pages: Path
) -> None:
    ticket = write_picture(
        pages / "ticket.png", "https://example.org", encode_frame(backup.signed[0])
    )
    assert load(BackupSource("folder", (pages,))).phase == "locked"
    assert problem_of(BackupSource("files", tuple(pages.iterdir()))) == (
        "SOURCE_UNREADABLE",
        f"{ticket.name} has a code that is not from a backup. Open the pages without it.",
    )


@pytest.mark.usefixtures("scans")
def test_a_single_photo_without_codes_can_be_a_recovery_guide(blank: Path) -> None:
    code, detail = problem_of(BackupSource("files", (blank,)))
    assert code == "SOURCE_WITHOUT_CODES"
    assert detail.startswith("A recovery guide has no codes to scan.")


def test_missing_pages_with_the_signature_apart_are_scanned_once(
    pictures: tuple[Path, ...], tmp_path: Path, scans: CountedScans
) -> None:
    signature = tmp_path / "signature.txt"
    signature.write_text("no signature\n", encoding="utf-8")
    source = BackupSource("files", pictures[1:3], signature_text=signature)

    assert problem_of(source)[0] == "SOURCE_PAGES_MISSING"
    assert scans.files == list(pictures[1:3])


@pytest.mark.usefixtures("scans")
def test_a_photo_that_left_the_folder_is_forgotten(pages: Path, tmp_path: Path) -> None:
    opened = load(BackupSource("folder", (pages,)))
    stray = pages / "page-4.png"
    stray.rename(tmp_path / "elsewhere.png")

    found = read(opened)

    assert found.signatures == "missing"
    assert stray not in {paper.file for paper in opened.papers("locked").papers}
