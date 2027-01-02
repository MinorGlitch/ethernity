"""Which files the dialogs offer when they ask for a printed backup."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.file_rows import list_folder
from ethernity.app.desk.opening.backup_files import (
    SignatureFile,
    check_pages,
    describe_backup_files,
    mark_backup_files,
    signatures_in,
    source_from_files,
)
from tests.support.backups import small_backup, write_codes, write_scans


def test_a_folder_is_described_by_what_is_in_it(tmp_path: Path) -> None:
    folder = tmp_path / "scans"
    folder.mkdir()
    for name in ("a.pdf", "b.PDF", "c.png", "notes.md"):
        (folder / name).write_bytes(b"x")
    assert describe_backup_files(folder) == "2 PDFs, 1 image"
    assert describe_backup_files(folder / "notes.md") == "not a backup"
    assert describe_backup_files(folder / "a.pdf") is None
    assert describe_backup_files(tmp_path) is None


def test_only_what_can_be_more_pages_of_the_opened_backup_can_be_chosen(tmp_path: Path) -> None:
    for name in ("backup", "update-03"):
        (tmp_path / name).mkdir()
    for name in ("page.pdf", "guide.txt", "inventory.csv"):
        (tmp_path / name).write_bytes(b"x")
    listing = list_folder(tmp_path)
    loaded = (tmp_path / "backup",)
    problems = {row.name: row.problem for row in mark_backup_files(listing, loaded).rows}
    assert problems == {
        "backup": "loaded",
        "update-03": None,
        "page.pdf": None,
        "guide.txt": None,
        "inventory.csv": "not_backup",
    }
    pages = mark_backup_files(listing, loaded, only_scans=True).rows
    assert {row.name: row.problem for row in pages} == problems | {"guide.txt": "not_scan"}


def test_a_text_file_is_typed_text_or_exported_codes(tmp_path: Path) -> None:
    codes = write_codes(tmp_path / "codes.txt", small_backup().signed)
    guide = tmp_path / "guide.txt"
    guide.write_text(small_backup().original.text, encoding="utf-8")
    assert source_from_files([codes]).form == "export"
    assert source_from_files([guide]).form == "text_file"
    assert source_from_files([codes, guide]).form == "files"
    assert source_from_files([tmp_path]).form == "folder"
    assert source_from_files([tmp_path / "gone.txt"]).form == "text_file"


@pytest.mark.slow
def test_pages_that_can_not_be_read_are_left_out_and_named(tmp_path: Path) -> None:
    folder = write_scans(tmp_path / "update", page=small_backup().signed)
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"no pages in here")
    empty = tmp_path / "empty"
    empty.mkdir()
    gone = tmp_path / "gone.png"

    assert check_pages([folder]).words is None
    one = check_pages([bad, folder])
    assert (one.usable, one.words) == ((folder,), "bad.pdf can't be read. It is not added.")
    assert check_pages([gone]).words == "gone.png can't be opened. It is not added."
    several = check_pages([bad, empty, gone, folder])
    assert several.usable == (folder,)
    assert several.words == "bad.pdf and 2 others can't be used. They are not added."


def test_signatures_come_from_a_text_file_and_from_nothing_else(tmp_path: Path) -> None:
    codes = write_codes(tmp_path / "codes.txt", small_backup().signed)
    typed, scan = tmp_path / "typed.txt", tmp_path / "scan.pdf"
    typed.write_text("=== AUTH FRAME ===\n", encoding="utf-8")
    scan.write_bytes(b"%PDF")

    assert signatures_in([typed]) == SignatureFile(text=typed)
    assert signatures_in([codes]) == SignatureFile(codes=codes)
    # Without a file they are read from the backup.
    assert signatures_in([]) == SignatureFile()
    for other in ([scan], [tmp_path], [typed, codes]):
        refused = signatures_in(other)
        assert (refused.text, refused.codes) == (None, None)
        assert refused.issue is not None
        assert refused.issue.message == "Signatures come as a text file. This is something else."
