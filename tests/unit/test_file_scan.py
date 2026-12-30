"""Listing, marking and measuring files that a task is going to take."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from ethernity.app.desk.file_rows import (
    FileRow,
    can_be_marked,
    format_size,
    is_large_backup,
    list_folder,
    measured_row,
    name_problem,
    with_shares,
)
from ethernity.app.desk.screens import backup_files
from ethernity.core.bounds import MAX_DECOMPRESSED_PAYLOAD_BYTES, MAX_MANIFEST_FILES
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_scan import (
    InputMeasure,
    MarkLookup,
    add_mark,
    mark_state,
    measure_input,
    measure_inputs,
    remove_mark,
)


def _write(path: Path, size: int = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _link(path: Path, target: Path) -> Path:
    try:
        path.symlink_to(target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"links are unavailable: {exc}")
    return path


def _lock(path: Path) -> None:
    path.chmod(0)
    if os.access(path, os.R_OK):
        path.chmod(0o700)
        pytest.skip("this user can read everything")


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 B"),
        (999, "999 B"),
        (1_000, "1.0 KB"),
        (99_949, "99.9 KB"),
        (99_950, "100 KB"),
        (999_499, "999 KB"),
        (999_500, "1.0 MB"),
        (12_000_000_000_000, "12000 GB"),
    ],
)
def test_sizes_are_short_and_count_in_thousands(size: int, text: str) -> None:
    assert format_size(size) == text


def test_measuring_a_folder_counts_every_file_below_it(tmp_path: Path) -> None:
    _write(tmp_path / "legal" / "deed.pdf", 30)
    _write(tmp_path / "legal" / "old" / "will.pdf", 12)

    assert measure_input(tmp_path / "legal") == InputMeasure(
        files=2, bytes=42, problem=None, complete=True
    )


def test_hidden_files_go_in(tmp_path: Path) -> None:
    _write(tmp_path / "legal" / "deed.pdf")
    _write(tmp_path / "legal" / ".DS_Store")
    _write(tmp_path / "legal" / ".git" / "config")

    measure = measure_input(tmp_path / "legal")

    assert measure.files == 3


def test_a_hidden_file_can_be_marked_itself(tmp_path: Path) -> None:
    assert measure_input(_write(tmp_path / ".env")).files == 1


def test_more_than_64_mib_says_too_large_without_reading_it(tmp_path: Path) -> None:
    big = _write(tmp_path / "photos" / "film.raw")
    os.truncate(big, MAX_DECOMPRESSED_PAYLOAD_BYTES)
    assert measure_input(tmp_path / "photos").problem is None

    _write(tmp_path / "photos" / "one-more.jpg")
    measure = measure_input(tmp_path / "photos")

    assert (measure.problem, measure.complete) == ("too_large", False)


def test_more_than_2048_files_says_too_many(tmp_path: Path) -> None:
    folder = tmp_path / "letters"
    folder.mkdir()
    for number in range(MAX_MANIFEST_FILES):
        (folder / f"{number}.txt").touch()
    assert measure_input(folder).problem is None

    outside = _write(tmp_path / "one-more.txt")
    measure = measure_inputs((folder, outside))

    assert (measure.problem, measure.complete) == ("too_many_files", False)


def test_an_empty_folder_has_nothing_to_back_up(tmp_path: Path) -> None:
    (tmp_path / "legal" / "old").mkdir(parents=True)

    assert measure_input(tmp_path / "legal").problem == "empty"


def test_an_empty_folder_beside_a_file_is_no_problem(tmp_path: Path) -> None:
    (tmp_path / "legal").mkdir()

    measure = measure_inputs((tmp_path / "legal", _write(tmp_path / "codes.txt")))

    assert (measure.files, measure.problem) == (1, None)


def test_a_file_that_is_gone_is_named_and_the_rest_is_still_measured(tmp_path: Path) -> None:
    there = _write(tmp_path / "codes.txt", 5)
    gone = tmp_path / "trust.pdf"

    measure = measure_inputs((gone, there))

    assert (measure.files, measure.bytes) == (1, 5)
    assert (measure.problem, measure.problem_paths) == ("missing", (gone,))


def test_a_link_inside_a_folder_is_named(tmp_path: Path) -> None:
    deed = _write(tmp_path / "legal" / "deed.pdf")
    link = _link(tmp_path / "legal" / "copy.pdf", deed)

    measure = measure_input(tmp_path / "legal")

    assert (measure.problem, measure.problem_paths) == ("link", (link,))


def test_a_locked_folder_inside_is_not_skipped_in_silence(tmp_path: Path) -> None:
    _write(tmp_path / "legal" / "deed.pdf")
    locked = _write(tmp_path / "legal" / "private" / "will.pdf").parent
    _lock(locked)
    try:
        measure = measure_input(tmp_path / "legal")
    finally:
        locked.chmod(0o700)

    assert (measure.problem, measure.problem_paths) == ("unreadable", (locked,))


def test_measuring_stops_when_asked(tmp_path: Path) -> None:
    _write(tmp_path / "legal" / "deed.pdf")
    control = ExecutionControl()
    control.request_cancel()

    with execution_session(control), pytest.raises(OperationCancelled):
        measure_input(tmp_path / "legal")


def test_a_folder_lists_folders_first_and_one_level_only(tmp_path: Path) -> None:
    _write(tmp_path / "Zebra.txt", 7)
    _write(tmp_path / "accounts.kdbx", 3)
    _write(tmp_path / "legal" / "deed.pdf")

    listing = list_folder(tmp_path)

    assert listing.problem is None
    assert [(row.name, row.folder, row.size, row.count) for row in listing.rows] == [
        ("legal", True, None, None),
        ("accounts.kdbx", False, 3, None),
        ("Zebra.txt", False, 7, None),
    ]
    assert listing.rows[0].key == str(tmp_path / "legal")


def _shown(folder: Path, state: BackupRequest) -> tuple[FileRow, ...]:
    listed = {str(folder): list_folder(folder, state.marked).rows}
    return backup_files.marked_rows(listed, state, None, {})[str(folder)]


def test_a_listing_shows_what_is_marked(tmp_path: Path) -> None:
    deed = _write(tmp_path / "legal" / "deed.pdf")
    codes = _write(tmp_path / "codes.txt")
    _write(tmp_path / "notes.txt")

    rows = _shown(tmp_path, BackupRequest(input_paths=[deed, codes]))

    assert {row.name: row.marked for row in rows} == {
        "legal": "part",
        "codes.txt": "yes",
        "notes.txt": "no",
    }
    nested = _shown(tmp_path / "legal", BackupRequest(input_dirs=[tmp_path]))
    assert [row.marked for row in nested] == ["yes"]


def _calls(work: Callable[[], object]) -> int:
    """Count the function calls that some work takes, which is the same on every machine."""

    calls = 0
    before = sys.getprofile()

    def count(frame: object, event: str, arg: object) -> None:
        nonlocal calls
        calls += event in ("call", "c_call")

    sys.setprofile(count)
    try:
        work()
    finally:
        sys.setprofile(before)
    return calls


def test_listing_a_folder_with_many_marks_takes_no_more_for_each_file(tmp_path: Path) -> None:
    calls = []
    for number in (50, 200):
        folder = tmp_path / str(number)
        files = [_write(folder / f"{name}.txt") for name in range(number)]
        marked = remove_mark((folder,), files[0])
        assert len(marked) == number - 1
        state = BackupRequest(input_paths=list(marked))
        calls.append(_calls(lambda folder=folder, state=state: _shown(folder, state)))

    few, many = calls
    assert many < 5 * few


def test_asking_for_one_mark_at_a_time_takes_no_more_with_many_marks(tmp_path: Path) -> None:
    asked = [tmp_path / f"{number}.txt" for number in range(20)]
    lookups = [
        MarkLookup(tmp_path / f"{number}.txt" for number in range(1, marks)) for marks in (50, 200)
    ]

    few, many = (
        _calls(lambda lookup=lookup: [lookup.state(path) for path in asked]) for lookup in lookups
    )

    assert many < 2 * few


def test_one_lookup_tells_the_marks_of_many_paths(tmp_path: Path) -> None:
    legal, codes = tmp_path / "legal", tmp_path / "codes.txt"
    paths = (tmp_path, legal, legal / "old" / "will.pdf", codes, tmp_path / "notes.txt")

    lookup = MarkLookup((legal, codes))

    states = [lookup.state(path) for path in paths]
    assert states == ["part", "yes", "yes", "yes", "no"]
    assert states == [mark_state(path, (legal, codes)) for path in paths]


def test_a_marked_file_that_is_gone_stays_in_the_list(tmp_path: Path) -> None:
    _write(tmp_path / "will.pdf")

    rows = _shown(tmp_path, BackupRequest(input_paths=[tmp_path / "trust.pdf"]))

    assert [(row.name, row.marked, row.problem) for row in rows] == [
        ("trust.pdf", "yes", "missing"),
        ("will.pdf", "no", None),
    ]


def test_a_listing_says_which_rows_cannot_be_used(tmp_path: Path) -> None:
    _link(tmp_path / "copy.pdf", _write(tmp_path / "deed.pdf"))
    os.truncate(_write(tmp_path / "film.raw"), MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)

    problems = {row.name: row.problem for row in list_folder(tmp_path).rows}

    assert problems == {"copy.pdf": "link", "deed.pdf": None, "film.raw": "too_large"}


def test_a_folder_that_cannot_be_listed_says_why(tmp_path: Path) -> None:
    assert list_folder(tmp_path / "nowhere").problem == "missing"
    assert list_folder(_write(tmp_path / "deed.pdf")).problem == "not_folder"


def test_a_path_that_no_disk_can_have_cannot_be_opened(tmp_path: Path) -> None:
    path = tmp_path / "bad\0name"

    assert list_folder(path).problem == "unreadable"
    measure = measure_input(path)
    assert (measure.problem, measure.problem_paths) == ("unreadable", (path,))
    row = next(row for row in list_folder(tmp_path, [path]).rows)
    assert (row.name, row.problem) == ("bad\0name", "unreadable")


def test_a_locked_folder_says_so_in_its_row_and_when_opened(tmp_path: Path) -> None:
    locked = tmp_path / "private"
    locked.mkdir()
    _lock(locked)
    try:
        row = list_folder(tmp_path).rows[0]
        listing = list_folder(locked)
    finally:
        locked.chmod(0o700)

    assert (row.problem, listing.problem) == ("unreadable", "unreadable")


def test_a_measured_folder_row_gets_its_size_and_count(tmp_path: Path) -> None:
    _write(tmp_path / "legal" / "deed.pdf", 30)
    (row,) = list_folder(tmp_path).rows

    measured = measured_row(row, measure_input(tmp_path / "legal"))

    assert (measured.size, measured.count, measured.problem) == (30, 1, None)


def test_a_folder_that_was_too_big_to_measure_claims_no_size(tmp_path: Path) -> None:
    os.truncate(_write(tmp_path / "photos" / "film.raw"), MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)
    (row,) = list_folder(tmp_path).rows

    measured = measured_row(row, measure_input(tmp_path / "photos"))

    assert (measured.size, measured.count, measured.problem) == (None, None, "too_large")


@pytest.mark.parametrize(
    ("row", "can"),
    [
        (FileRow(key="deed", name="deed", folder=False), True),
        (FileRow(key="film", name="film", folder=False, problem="too_large"), False),
        # Without this nobody could take its mark off again.
        (FileRow(key="film", name="film", folder=False, problem="missing", marked="yes"), True),
        # Something in it can still be good, and marking it is how to find out.
        (FileRow(key="legal", name="legal", folder=True, problem="unreadable"), True),
    ],
)
def test_only_a_file_with_a_problem_can_not_be_marked(row: FileRow, can: bool) -> None:
    assert can_be_marked(row) == can


@pytest.mark.parametrize(
    ("files", "complete", "packed", "large"),
    [
        (20, True, None, False),
        (21, True, None, True),
        (3, False, None, True),
        (3, True, 250, False),
        (3, True, 251, True),
    ],
)
def test_a_backup_is_large_with_many_files_or_a_quarter_of_what_fits(
    files: int, complete: bool, packed: int | None, large: bool
) -> None:
    measure = InputMeasure(files=files, bytes=9000, problem=None, complete=complete)

    assert is_large_backup(measure, packed_bytes=packed, limit_bytes=1000) == large


def test_a_backup_that_was_not_measured_is_not_large() -> None:
    assert not is_large_backup(None, packed_bytes=None, limit_bytes=1000)


def test_shares_compare_marked_rows_with_the_largest_of_them() -> None:
    rows = (
        FileRow(key="legal", name="legal", folder=True, size=900, marked="yes"),
        FileRow(key="deed", name="deed", folder=False, size=200, marked="yes"),
        FileRow(key="will", name="will", folder=False, size=50, marked="yes"),
        FileRow(key="film", name="film", folder=False, size=5000, marked="no"),
        FileRow(key="new", name="new", folder=True, marked="yes"),
    )

    shares = [row.share for row in with_shares(rows, opened=("legal",))]

    assert shares == [None, 1.0, 0.25, None, None]


def test_biggest_files_come_first_whatever_folder_they_are_in(tmp_path: Path) -> None:
    deed = _write(tmp_path / "legal" / "deed.pdf", 20)
    film = _write(tmp_path / "photos" / "2026" / "film.raw", 80)
    codes = _write(tmp_path / "codes.txt", 5)

    state = BackupRequest(input_dirs=[tmp_path / "legal", tmp_path / "photos"], input_paths=[codes])
    found = backup_files.flat_files(state.marked, {}, tmp_path)
    rows = backup_files.marked_rows({"": found}, state, None, {})[""]

    assert [(row.key, row.size, row.share, row.marked) for row in rows] == [
        (str(film), 80, 1.0, "yes"),
        (str(deed), 20, 0.25, "yes"),
        (str(codes), 5, 0.0625, "yes"),
    ]


def test_the_flat_list_limits_readable_files_before_merging_with_open_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _write(tmp_path / "a", 1)
    listed = {str(tmp_path): list_folder(tmp_path).rows}
    first.write_bytes(b"longer")
    second = _write(tmp_path / "b", 6)
    extra = _write(tmp_path / "extra", 10)
    monkeypatch.setattr(backup_files, "MAX_MANIFEST_FILES", 3)

    marked = (tmp_path / "missing", first, first, second, extra)
    rows = backup_files.flat_files(marked, listed, tmp_path)

    # Both reads of a count, the missing file does not. Its fresh size ties with b.
    assert [(row.name, row.size) for row in rows] == [("a", 6), ("b", 6)]


def test_marking_a_folder_takes_over_the_marks_inside_it(tmp_path: Path) -> None:
    deed = tmp_path / "legal" / "deed.pdf"
    codes = tmp_path / "codes.txt"

    assert add_mark((deed, codes), tmp_path / "legal") == (codes, tmp_path / "legal")


def test_marking_inside_a_marked_folder_changes_nothing(tmp_path: Path) -> None:
    marked = (tmp_path / "legal",)

    assert add_mark(marked, tmp_path / "legal" / "deed.pdf") == marked
    assert add_mark(marked, tmp_path / "legal") == marked


def test_unmarking_deep_inside_a_marked_folder_keeps_everything_else(tmp_path: Path) -> None:
    legal = tmp_path / "legal"
    deed = _write(legal / "deed.pdf")
    hidden = _write(legal / ".notes")
    will = _write(legal / "old" / "will.pdf")
    draft = _write(legal / "old" / "draft.pdf")

    marked = remove_mark((legal,), will)

    assert set(marked) == {deed, hidden, draft}
    assert mark_state(will, marked) == "no"
    assert mark_state(legal, marked) == "part"


def test_unmarking_a_folder_drops_the_marks_inside_it(tmp_path: Path) -> None:
    deed = tmp_path / "legal" / "deed.pdf"

    assert remove_mark((deed,), tmp_path / "legal") == ()


def test_a_folder_with_a_similar_name_is_another_folder(tmp_path: Path) -> None:
    assert mark_state(tmp_path / "legal-old" / "deed.pdf", (tmp_path / "legal",)) == "no"


def test_a_name_with_a_folder_in_it_or_nothing_is_no_name() -> None:
    for name in ("", ".", "..", "one/two", "/"):
        assert name_problem(name) == "Type a name, without a folder in it.", f"name {name!r}"


def test_any_other_name_can_be_given() -> None:
    for name in ("records", ".hidden", "two words.pdf", "~"):
        assert name_problem(name) is None, f"name {name!r}"
