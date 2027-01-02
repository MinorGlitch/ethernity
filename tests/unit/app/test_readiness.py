"""What the bottom bar of a new backup says, and what its button does about it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.app.desk.backup_edits import BackupEdits, set_own_passphrase
from ethernity.app.desk.printing.page_plan import (
    BackupCount,
    DocumentPages,
    PagePlan,
    backup_count_key,
    documents_to_make,
)
from ethernity.app.desk.readiness import (
    Readiness,
    WayOut,
    backup_readiness,
    is_counting,
    review_waits_for_count,
)
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.output_checks import check_save_folder
from tests.support.commands import locked_folder

READ_ONLY = JobIssue(code="SAVE_FOLDER_READ_ONLY", message="this folder is read-only")
CHANGE_FOLDER = WayOut("change_folder", "Change folder")
COUNTING = "6 PDFs, counting pages"


@pytest.fixture
def state(tmp_path: Path) -> BackupRequest:
    return BackupRequest(input_paths=[tmp_path / "note.txt"], output_dir=tmp_path)


@pytest.fixture
def locked(tmp_path: Path) -> Iterator[Path]:
    with locked_folder(tmp_path) as folder:
        yield folder


def _count(state: BackupRequest, *pages: int) -> BackupCount:
    documents = tuple(
        replace(document, pages=number)
        for document, number in zip(documents_to_make(state).documents, pages, strict=True)
    )
    return BackupCount(key=backup_count_key(state), plan=PagePlan(documents=documents, exact=False))


def _refused(state: BackupRequest, code: str, message: str, *paths: Path) -> BackupCount:
    return BackupCount(
        key=backup_count_key(state),
        problem=JobIssue(code=code, message=message),
        problem_paths=paths,
    )


def test_an_empty_backup_asks_for_files() -> None:
    assert not is_counting(BackupRequest(), None)
    assert backup_readiness(BackupRequest(), None, None) == Readiness(
        "Mark something to back up", "asks", blocks=True
    )


def test_changing_a_counted_backup_makes_it_ready_to_count_again(state: BackupRequest) -> None:
    assert is_counting(state, None)
    assert backup_readiness(state, None, None) == Readiness(COUNTING, "counting", blocks=False)
    assert is_counting(state, BackupCount(key=backup_count_key(state)))

    count = _count(state, 14, 54, 2, 1, 1, 1)
    assert not is_counting(state, count)
    assert backup_readiness(state, count, None) == Readiness(
        "6 PDFs, about 73 pages", "ready", blocks=False
    )

    BackupEdits().set_sheet_count(state, 5)
    assert backup_readiness(state, count, None).words == "8 PDFs, counting pages"


def test_exact_pages_are_not_called_about(state: BackupRequest) -> None:
    documents = (DocumentPages(kind="backup", pages=1),)
    count = BackupCount(key=backup_count_key(state), plan=PagePlan(documents=documents, exact=True))

    assert backup_readiness(state, count, None).words == "1 PDF, 1 page"


def test_a_review_waits_for_the_count_only_after_one_that_did_not_fit(
    state: BackupRequest,
) -> None:
    fits = _count(state, 14, 54, 2, 1, 1, 1)
    refused = _refused(state, "BACKUP_TOO_LARGE", "1.8 MB too much")

    assert not is_counting(state, refused)
    assert review_waits_for_count(state, None, refused)
    assert not review_waits_for_count(state, None, fits)
    assert not review_waits_for_count(state, None, None)
    assert not review_waits_for_count(state, fits, refused)


@pytest.mark.parametrize("code", ["BACKUP_TOO_LARGE", "BACKUP_TOO_MANY_BYTES"])
def test_too_much_for_paper_offers_the_biggest_files(state: BackupRequest, code: str) -> None:
    readiness = backup_readiness(state, _refused(state, code, "1.8 MB too much"), None)

    assert readiness == Readiness(
        "Too much for paper",
        "wrong",
        blocks=True,
        way_out=WayOut("show_biggest", "Show the biggest"),
        detail="1.8 MB too much",
    )


def test_the_biggest_files_do_not_help_when_there_are_too_many(state: BackupRequest) -> None:
    count = _refused(state, "BACKUP_TOO_MANY_FILES", "More than 2,048 files are marked")

    readiness = backup_readiness(state, count, None)

    assert (readiness.words, readiness.blocks, readiness.way_out) == ("Too many files", True, None)


@pytest.mark.parametrize(
    ("names", "label"), [(("a",), "Leave it out"), (("a", "b"), "Leave them out")]
)
def test_files_that_are_gone_can_be_left_out(
    state: BackupRequest, names: tuple[str, ...], label: str
) -> None:
    count = _refused(state, "BACKUP_FILES_GONE", "1 file is gone", *map(Path, names))

    readiness = backup_readiness(state, count, None)

    assert (readiness.words, readiness.kind) == ("1 file is gone", "wrong")
    assert readiness.way_out == WayOut("leave_out", label)


@pytest.mark.parametrize("reason", ["GONE", "LINKED", "LOCKED"])
def test_a_folder_to_keep_paths_from_that_can_not_be_used_points_to_the_options(
    state: BackupRequest, reason: str
) -> None:
    count = _refused(state, f"BACKUP_BASE_DIR_{reason}", "The folder can't be used")

    assert backup_readiness(state, count, None) == Readiness(
        "Check your options", "wrong", blocks=True, detail="The folder can't be used"
    )


def test_a_save_folder_that_can_not_be_used_offers_another_one(state: BackupRequest) -> None:
    readiness = backup_readiness(state, _count(state, 1, 1, 1, 1, 1, 1), READ_ONLY)

    assert readiness == Readiness(
        "Can't save here",
        "wrong",
        blocks=True,
        way_out=CHANGE_FOLDER,
        detail="this folder is read-only",
    )


def test_a_new_save_folder_is_fine(state: BackupRequest) -> None:
    check = JobIssue(code="SAVE_FOLDER_NEW", message="this folder will be made", severity="info")

    assert backup_readiness(state, _count(state, 1, 1, 1, 1, 1, 1), check).kind == "ready"


def test_a_save_folder_that_is_a_file_is_found_without_the_check(
    state: BackupRequest, tmp_path: Path
) -> None:
    note = tmp_path / "note.txt"
    note.touch()
    state.output_dir = note

    assert backup_readiness(state, None, None).way_out == CHANGE_FOLDER


def test_a_save_folder_inside_a_locked_one_offers_another_one(
    state: BackupRequest, locked: Path
) -> None:
    state.output_dir = locked / "inside" / "papers"
    # Whether looking there fails depends on the version of Python.
    assert backup_readiness(state, None, None).words in ("Can't save here", COUNTING)

    check = check_save_folder(state.destination().parent)

    assert backup_readiness(state, None, check) == Readiness(
        "Can't save here",
        "wrong",
        blocks=True,
        way_out=CHANGE_FOLDER,
        detail="this folder can't be made here",
    )


def test_choices_that_do_not_go_together_block_the_button(state: BackupRequest) -> None:
    BackupEdits().set_signing_key(state, "sharded")
    state.signing_key_shard_count = 2

    readiness = backup_readiness(state, None, None)

    assert (readiness.words, readiness.kind, readiness.blocks) == (
        "Check your choices",
        "wrong",
        True,
    )
    assert readiness.detail == "Set both required and total key-shard counts."


def test_the_passphrase_is_in_no_words(state: BackupRequest) -> None:
    edits = BackupEdits()
    edits.set_sheet_count(state, 0)
    set_own_passphrase(state, "private words")

    for count in (None, _refused(state, "BACKUP_PASSPHRASE_TOO_LONG", "Your passphrase")):
        assert "private" not in repr(backup_readiness(state, count, READ_ONLY))
