"""What each update of a backup changed: which files, and the words for it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.formats.extension_mode import UpdateMode
from ethernity.tasks.backup_reader import changes_between
from ethernity.tasks.backup_snapshot import (
    BackupSource,
    Change,
    ChangeWords,
    LoadedVersion,
    count_changes,
)
from ethernity.tasks.open_backup import OpenBackup, read_backup
from ethernity.tasks.restore import changed_files, changes_inside, files_inside
from tests.unit.small_backups import PASSPHRASE, SmallBackup, small_backup, write_codes

Changes = dict[str, Change]
BOTH_MODES = pytest.mark.parametrize("mode", [UpdateMode.CUMULATIVE, UpdateMode.INCREMENTAL])

# What each update of ``small_backup(changing=True)`` does to the version before it.
FIRST: Changes = {"notes.txt": "changed", "photos/a.jpg": "new"}
SECOND: Changes = {"photos/a.jpg": "changed"}
THIRD: Changes = {"legal/old/will.txt": "new", "legal/will.txt": "changed"}
FOURTH: Changes = {"notes.txt": "changed"}


def changing(updates: int, mode: UpdateMode = UpdateMode.CUMULATIVE) -> SmallBackup:
    return small_backup(updates=updates, mode=mode, changing=True)


def versions_in(
    folder: Path, backup: SmallBackup, loaded: Iterable[int], *, unsigned: int | None = None
) -> tuple[LoadedVersion, ...]:
    """Open the original with these updates. The one that is ``unsigned`` has no signature."""

    frames = [*backup.original.signed]
    for index in loaded:
        document = backup.updates[index - 1]
        frames += document.pages if index == unsigned else document.signed
    opened = OpenBackup()
    opened.load(BackupSource("export", (write_codes(folder / "codes.txt", frames),)))
    opened.use_passphrase(PASSPHRASE)
    return read_backup(opened.reading()).versions


def told(versions: Iterable[LoadedVersion]) -> list[tuple[str, Changes, str]]:
    """The name of each version, what is new or changed in it, and since when."""

    return [(version.name, dict(version.changes), version.since) for version in versions]


def version_with(files: Mapping[str, int], changes: Changes) -> LoadedVersion:
    return LoadedVersion(
        index=1,
        name="update 01",
        state="usable",
        fingerprint="bb",
        files=tuple(files.items()),
        changes=tuple(changes.items()),
    )


# Between two versions


def test_a_file_is_new_or_changed_or_not_told() -> None:
    before = {"same.txt": b"1", "other.txt": b"2"}
    after = {"same.txt": b"1", "other.txt": b"3", "added.txt": b"1"}

    assert changes_between(before, after) == (("other.txt", "changed"), ("added.txt", "new"))


def test_a_file_that_is_gone_is_no_change() -> None:
    assert changes_between({"a.txt": b"1", "b.txt": b"2"}, {"a.txt": b"1"}) == ()
    assert changes_between({}, {}) == ()


def test_the_same_contents_at_another_path_are_a_new_file() -> None:
    assert changes_between({"a.txt": b"1"}, {"a.txt": b"1", "b.txt": b"1"}) == (("b.txt", "new"),)


# In a real backup


@BOTH_MODES
def test_each_update_is_compared_with_the_version_before_it(
    tmp_path: Path, mode: UpdateMode
) -> None:
    versions = versions_in(tmp_path, changing(4, mode), (1, 2, 3, 4))

    assert told(versions) == [
        ("original", {}, ""),
        ("update 01", FIRST, ""),
        ("update 02", SECOND, ""),
        ("update 03", THIRD, ""),
        ("update 04", FOURTH, ""),
    ]


def test_other_contents_of_the_same_size_are_a_change(tmp_path: Path) -> None:
    original, first = versions_in(tmp_path, changing(1), (1,))

    assert dict(original.files)["notes.txt"] == dict(first.files)["notes.txt"]
    assert dict(first.changes)["notes.txt"] == "changed"


def test_what_a_missing_update_did_is_among_the_changes_and_that_is_told(tmp_path: Path) -> None:
    versions = versions_in(tmp_path, changing(3), (1, 3))

    assert told(versions) == [
        ("original", {}, ""),
        ("update 01", FIRST, ""),
        ("update 02", {}, ""),
        ("update 03", SECOND | THIRD, "since update 01"),
    ]


def test_with_several_gaps_each_update_says_what_it_is_compared_with(tmp_path: Path) -> None:
    versions = versions_in(tmp_path, changing(4), (2, 4))

    assert told(versions) == [
        ("original", {}, ""),
        ("update 01", {}, ""),
        ("update 02", FIRST, "since the original"),
        ("update 03", {}, ""),
        # The notes are what they were at first, but not what they were in update 02.
        ("update 04", THIRD | FOURTH, "since update 02"),
    ]


def test_an_update_that_can_not_be_used_is_passed_over_like_a_missing_one(tmp_path: Path) -> None:
    versions = versions_in(tmp_path, changing(3), (1, 2, 3), unsigned=2)

    assert [version.state for version in versions] == ["usable", "usable", "not_signed", "usable"]
    assert told(versions)[2:] == [
        ("update 02", {}, ""),
        ("update 03", SECOND | THIRD, "since update 01"),
    ]


def test_updates_that_need_a_missing_one_have_no_changes(tmp_path: Path) -> None:
    versions = versions_in(tmp_path, changing(3, UpdateMode.INCREMENTAL), (2, 3))

    assert [version.state for version in versions[2:]] == ["needs_earlier", "needs_earlier"]
    assert {(version.changes, version.since) for version in versions} == {((), "")}


def test_the_paths_are_not_shown_when_a_version_is_printed(tmp_path: Path) -> None:
    assert "photos" not in repr(versions_in(tmp_path, changing(1), (1,)))


# In words


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ((), []),
        (("new",), [("new", "1 new")]),
        (("changed", "changed"), [("changed", "2 changed")]),
        (("changed", "new", "changed"), [("new", "1 new"), ("changed", "2 changed")]),
    ],
)
def test_only_what_there_is_gets_counted(
    changes: tuple[Change, ...], words: list[tuple[Change, str]]
) -> None:
    assert count_changes(changes) == tuple(ChangeWords(*each) for each in words)


def test_nothing_is_said_about_a_gap_without_changes() -> None:
    version = version_with({"a.txt": 1}, {})

    assert version.change_counts == ()
    assert replace(version, compared_with=0).since == ""


def test_a_folder_counts_the_changes_of_all_folders_in_it() -> None:
    files = {"a/b/one.md": 1, "a/b/two.md": 2, "a/three.md": 3, "ab/four.md": 4, "five.md": 5}
    version = version_with(
        files, {"a/b/one.md": "new", "a/three.md": "changed", "a/b/two.md": "new", "five.md": "new"}
    )

    found = {
        key: ", ".join(each.words for each in changes)
        for key, changes in changes_inside(version).items()
    }

    assert found == {
        "a": "2 new, 1 changed",
        "a/b": "2 new",
        "a/b/one.md": "new",
        "a/b/two.md": "new",
        "a/three.md": "changed",
        "five.md": "new",
    }
    # They are the keys of the rows that the same version lists.
    rows = {row.key for listed in files_inside(version).listed.values() for row in listed}
    assert found.keys() < rows


def test_a_version_without_changes_has_nothing_to_tell_or_list() -> None:
    version = version_with({"a/one.md": 1}, {})

    assert changes_inside(version) == {}
    assert changed_files(version) == ()


def test_the_changed_files_are_listed_from_all_folders() -> None:
    version = version_with(
        {"a/b/one.md": 10, "a/two.md": 80, "three.md": 40},
        {"a/b/one.md": "new", "three.md": "changed"},
    )

    assert [(row.key, row.name, row.size, row.share) for row in changed_files(version)] == [
        ("a/b/one.md", "one.md", 10, 0.25),
        ("three.md", "three.md", 40, 1),
    ]
