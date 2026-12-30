"""The one number that is kept between two counts of the same pages."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from ethernity.jobs.shared.kept_size import KeptSize


def _never() -> int:
    raise AssertionError("This size is known")


def test_what_has_the_same_name_is_packed_once() -> None:
    kept = KeptSize()
    assert kept.of(lambda: "will", lambda: 12) == 12
    assert kept.of(lambda: "will", _never) == 12


def test_another_name_is_packed_and_takes_the_place_of_the_first() -> None:
    kept = KeptSize()
    kept.of(lambda: "will", lambda: 12)
    assert kept.of(lambda: "photos", lambda: 34) == 34
    assert kept.of(lambda: "photos", _never) == 34
    assert kept.of(lambda: "will", lambda: 56) == 56


def test_what_changes_while_it_is_packed_is_packed_again() -> None:
    kept, version = KeptSize(), ["first"]

    def pack() -> int:
        version[0] = "second"
        return 12

    assert kept.of(lambda: version[0], pack) == 12
    assert kept.of(lambda: version[0], lambda: 34) == 34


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
