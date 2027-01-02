"""The one number that is kept between two counts of the same pages."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.source_files import source_files_version
from tests.support.counting import edit_in_place


def test_folder_version_tracks_added_and_removed_files(tmp_path: Path) -> None:
    source = [tmp_path]
    folder = tmp_path / "nested"
    folder.mkdir()
    before = source_files_version(source)
    entry = folder / "note"
    entry.write_bytes(b"first")
    added = source_files_version(source)
    assert added != before
    entry.unlink()
    assert source_files_version(source) != added


@pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")
def test_folder_version_tracks_edits_with_unchanged_size_and_mtime(tmp_path: Path) -> None:
    entry = tmp_path / "note"
    entry.write_bytes(b"first")
    before = source_files_version([tmp_path])
    edit_in_place(entry, b"other")
    assert source_files_version([tmp_path]) != before


def _never() -> int:
    raise AssertionError("This size is known")


def test_another_name_is_packed_and_takes_the_place_of_the_first() -> None:
    kept = KeptSize()
    kept.of(lambda: "will", lambda: 12)
    assert kept.of(lambda: "photos", lambda: 34) == 34
    assert kept.of(lambda: "photos", _never) == 34
    assert kept.of(lambda: "will", lambda: 56) == 56


def test_what_changes_for_a_moment_while_it_is_packed_is_packed_again() -> None:
    """Files can be moved away and back. Then the size is that of others with the old name."""

    kept, version = KeptSize(), ["first"]

    def pack() -> int:
        version[0] = "second"
        return 12

    kept.of(lambda: version[0], pack)
    version[0] = "first"
    assert kept.of(lambda: version[0], lambda: 34) == 34


def test_a_size_that_was_not_found_out_is_not_kept() -> None:
    kept = KeptSize()

    def fail() -> int:
        raise OSError("gone")

    with pytest.raises(OSError, match="gone"):
        kept.of(lambda: "will", fail)
    assert kept.of(lambda: "will", lambda: 12) == 12


def test_two_counts_at_once_never_mix_a_name_with_the_size_of_the_other() -> None:
    kept = KeptSize()

    def while_another_one_is_packed(act: Callable[[], object]) -> int:
        act()
        return 12

    kept.of(
        lambda: "will",
        lambda: while_another_one_is_packed(lambda: kept.of(lambda: "photos", lambda: 34)),
    )
    assert kept.of(lambda: "will", _never) == 12
    assert kept.of(lambda: "photos", lambda: 34) == 34


def test_nothing_is_left_of_what_was_forgotten() -> None:
    kept = KeptSize()
    kept.of(lambda: "will", lambda: 12)
    kept.forget()
    assert kept.of(lambda: "will", lambda: 34) == 34
