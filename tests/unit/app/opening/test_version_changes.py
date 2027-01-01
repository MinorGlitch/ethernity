"""What each update of a backup changed: which files, and the words for it."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from rich.cells import cell_len

from ethernity.app.desk.opening.backup_reader import changes_between, lacking_between
from ethernity.app.desk.opening.backup_snapshot import (
    BackupSource,
    Change,
    LoadedVersion,
    OpenBackupSnapshot,
)
from ethernity.app.desk.opening.open_backup import OpenBackup, read_backup
from ethernity.app.desk.panels.rebuild_facts import left_out_note
from ethernity.app.desk.panels.restore_facts import (
    changed_files,
    changes_inside,
    lacking_note,
)
from ethernity.formats.extension_mode import UpdateMode
from tests.support.backups import (
    LATER,
    PASSPHRASE,
    SmallBackup,
    SmallDocument,
    small_backup,
    updates_on_another,
    write_codes,
)

Changes = dict[str, Change]
BOTH_MODES = pytest.mark.parametrize("mode", [UpdateMode.CUMULATIVE, UpdateMode.INCREMENTAL])

# What each update of ``small_backup(changing=True)`` does to the version before it.
FIRST: Changes = {"notes.txt": "changed", "photos/a.jpg": "new"}
SECOND: Changes = {"photos/a.jpg": "changed"}
THIRD: Changes = {"legal/old/will.txt": "new", "legal/will.txt": "changed"}
FOURTH: Changes = {"notes.txt": "changed"}
NOTHING_LACKING = ((), "")  # What a version says that has every file of the one before it.


def changing(updates: int, mode: UpdateMode = UpdateMode.CUMULATIVE) -> SmallBackup:
    return small_backup(updates=updates, mode=mode, changing=True)


def versions_in(
    folder: Path,
    backup: SmallBackup,
    loaded: Iterable[int],
    *,
    unsigned: int | None = None,
    more: Iterable[SmallDocument] = (),
) -> tuple[LoadedVersion, ...]:
    """Open the original with these updates. The one that is ``unsigned`` has no signature.

    ``more`` are updates that are not among those of ``backup``.
    """

    frames = [*backup.original.signed]
    for index in loaded:
        document = backup.updates[index - 1]
        frames += document.pages if index == unsigned else document.signed
    for document in more:
        frames += document.signed
    opened = OpenBackup()
    opened.load(BackupSource("export", (write_codes(folder / "codes.txt", frames),)))
    opened.use_passphrase(PASSPHRASE)
    return read_backup(opened.reading()).versions


def told(versions: Iterable[LoadedVersion]) -> list[tuple[str, Changes, str]]:
    """The name of each version, what is new or changed in it, and since when."""

    return [(version.name, dict(version.changes), version.since) for version in versions]


def opened_with(*versions: LoadedVersion) -> OpenBackupSnapshot:
    return OpenBackupSnapshot(phase="open", form="folder", versions=versions)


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


def test_the_files_that_are_only_in_the_version_before_are_lacking() -> None:
    before = {"b.txt": b"2", "a.txt": b"1", "c.txt": b"3"}

    assert lacking_between(before, {"b.txt": b"4", "d.txt": b"1"}) == ("a.txt", "c.txt")
    assert lacking_between(["c.txt", "a.txt", "b.txt"], {"b.txt"}) == ("c.txt", "a.txt")
    assert lacking_between(before, before | {"d.txt": b"1"}) == ()
    assert lacking_between({}, {"a.txt": b"1"}) == ()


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
    assert {(version.lacking, version.lack) for version in versions} == {NOTHING_LACKING}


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
    assert {(version.lacking, version.lack) for version in versions} == {NOTHING_LACKING}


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
    assert {(version.lacking, version.lack) for version in versions} == {NOTHING_LACKING}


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
    assert {(version.lacking, version.lack) for version in versions} == {NOTHING_LACKING}


def test_the_paths_are_not_shown_when_a_version_is_printed(tmp_path: Path) -> None:
    assert "photos" not in repr(versions_in(tmp_path, changing(1), (1,)))
    lacking = versions_in(tmp_path, small_backup(updates=1), (1,), more=updates_on_another())
    assert "photos" not in repr(lacking)


def test_nothing_is_lacking_in_an_update_that_is_loaded_without_those_before_it(
    tmp_path: Path,
) -> None:
    versions = versions_in(tmp_path, changing(4), (4,))

    assert {(version.lacking, version.lack) for version in versions} == {NOTHING_LACKING}


def test_an_update_made_without_the_one_before_it_lacks_what_that_one_added(
    tmp_path: Path,
) -> None:
    backup = small_backup(updates=1)

    versions = versions_in(tmp_path, backup, (1,), more=updates_on_another()[:1])

    assert [(version.name, version.state) for version in versions] == [
        ("original", "usable"),
        ("update 01", "usable"),
        ("update 02", "usable"),
    ]
    assert [(version.lacking, version.lack) for version in versions] == [
        ((), ""),
        ((), ""),
        (("photos/a.jpg",), "1 not in this one"),
    ]
    # What it has that update 01 has not is new, as in every other update.
    assert told(versions)[2] == ("update 02", {"photos/b.jpg": "new", "keys.txt": "new"}, "")
    assert "photos/a.jpg" not in dict(versions[2].files)


def test_an_update_made_on_one_that_lacks_a_file_lacks_it_too(tmp_path: Path) -> None:
    backup = small_backup(updates=1)

    *_, second, third = versions_in(tmp_path, backup, (1,), more=updates_on_another())

    assert (third.name, third.state, third.is_newest) == ("update 03", "usable", True)
    # It has all files of update 02. The one of update 01 is in neither.
    assert told([third]) == [("update 03", {LATER: "new"}, "")]
    assert second.lacking == third.lacking == ("photos/a.jpg",)


def test_nothing_is_lacking_while_the_update_with_the_file_is_not_loaded(tmp_path: Path) -> None:
    versions = versions_in(tmp_path, small_backup(updates=0), (), more=updates_on_another())

    assert [version.state for version in versions] == ["usable", "not_loaded", "usable", "usable"]
    assert {version.lacking for version in versions} == {()}
    assert versions[2].since == "since the original"


# In words


def test_nothing_is_left_out_of_a_backup_without_a_version_to_use() -> None:
    lacks = replace(version_with({"z.txt": 1}, {}), lacking=("a.txt",))

    assert left_out_note(opened_with(lacks)) == ""


def test_a_path_in_wide_letters_takes_no_more_room_on_screen() -> None:
    wide = f"{chr(0x6587) * 40}.txt"
    version = replace(version_with({"z.txt": 1}, {}), lacking=(wide,))

    named = lacking_note(version).removesuffix(".").split(": ")[1]

    assert named.endswith(".txt") and cell_len(named) in (47, 48)


def test_a_name_that_could_change_the_screen_is_shown_as_text() -> None:
    version = replace(version_with({"z.txt": 1}, {}), lacking=("a\x1b[31m.txt",))

    assert "\x1b" not in lacking_note(version)
    assert "\N{REPLACEMENT CHARACTER}[31m.txt" in lacking_note(version)


def test_changes_in_nested_folders_do_not_leak_to_siblings_with_a_shared_prefix() -> None:
    version = version_with(
        {"a/b/one.md": 1, "a/c.md": 2, "ab/two.md": 3},
        {"a/b/one.md": "new", "a/c.md": "changed"},
    )

    changes = changes_inside(version)
    assert {entry.words for entry in changes["a"]} == {"1 new", "1 changed"}
    assert "ab" not in changes
    assert {row.key for row in changed_files(version)} == {"a/b/one.md", "a/c.md"}
