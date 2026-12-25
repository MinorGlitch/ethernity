"""Comparing a fingerprint that the user kept with the ones of the opened backup."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from ethernity.tasks.fingerprint import compare_fingerprint, in_groups


@dataclass(frozen=True)
class Version:
    name: str
    fingerprint: str | None
    is_newest: bool = False


ORIGINAL = Version("original", "ab" * 32)
ALONE = Version("original", "ab" * 32, is_newest=True)
FIRST = Version("update 01", "0123456789abcdef" * 4)
NEWEST = Version("update 02", "8d44f129" + "57ac" * 14, is_newest=True)
VERSIONS = (ORIGINAL, FIRST, NEWEST)
assert NEWEST.fingerprint is not None


def test_a_whole_fingerprint_is_shown_in_sixteen_groups_of_four() -> None:
    groups = in_groups("8d44f129" + "57ac" * 14)

    assert len(groups) == 16
    assert groups[:3] == ("8d44", "f129", "57ac")


@pytest.mark.parametrize("typed", ["", "  \n "])
def test_nothing_typed_is_not_checked(typed: str) -> None:
    match = compare_fingerprint(typed, VERSIONS)

    assert match.verdict == "not_checked"
    assert match.groups == ()
    assert match.version is None
    assert match.words == "Not checked yet."


def test_the_beginning_of_the_newest_one_matches_so_far() -> None:
    match = compare_fingerprint("8d44 f129 57ac", VERSIONS)

    assert match.verdict == "matches_so_far"
    assert match.matching == 12
    assert match.words == "12 of 64 match so far"
    assert [(group.text, group.state) for group in match.groups] == [
        ("8d44", "match"),
        ("f129", "match"),
        ("57ac", "match"),
    ]
    assert match.version is None


@pytest.mark.parametrize(
    "written",
    [
        lambda whole: whole,
        lambda whole: f"  {whole.upper()}\n",
        lambda whole: " ".join(in_groups(whole)),
        lambda whole: "\n".join((whole[:32], whole[32:])),
        lambda whole: "-".join(in_groups(whole)),
    ],
)
def test_the_whole_fingerprint_matches_however_it_is_written(written) -> None:
    match = compare_fingerprint(written(NEWEST.fingerprint), VERSIONS)

    assert match.verdict == "match"
    assert match.version == "update 02"
    assert match.fingerprint == NEWEST.fingerprint
    assert match.words == "It matches."
    assert match.detail == "Update 02 is the version you saved this for."


def test_a_wrong_group_is_marked_while_typing() -> None:
    match = compare_fingerprint("8d44 f12", VERSIONS)
    wrong = compare_fingerprint("8d44 e129 57", VERSIONS)

    assert [group.state for group in match.groups] == ["match", "open"]
    assert [group.state for group in wrong.groups] == ["match", "differs", "open"]
    assert wrong.verdict == "different"
    assert wrong.matching == 4
    assert wrong.words == "This is not update 02's. Check your typing first."
    assert wrong.detail == "If it is right, look for a newer one."


def test_the_fingerprint_of_an_older_version_is_named_but_does_not_confirm_the_newest() -> None:
    match = compare_fingerprint(FIRST.fingerprint or "", VERSIONS)

    assert match.verdict == "older_version"
    assert match.version == "update 01"
    assert match.fingerprint is None
    assert match.words == "This is update 01's."
    assert match.detail == "You have loaded update 02, which is newer."


def test_a_fingerprint_of_nothing_that_is_loaded_is_different() -> None:
    match = compare_fingerprint("f" * 64, VERSIONS)

    assert match.verdict == "different"
    assert match.fingerprint is None
    assert match.version is None


def test_only_a_whole_fingerprint_of_nothing_that_is_loaded_may_be_of_a_newer_update() -> None:
    assert compare_fingerprint("f" * 64, VERSIONS).may_be_newer
    for typed in ("f" * 63, FIRST.fingerprint, NEWEST.fingerprint, "8d44", "8d44 hello"):
        assert not compare_fingerprint(typed or "", VERSIONS).may_be_newer


def test_an_update_that_can_not_be_used_is_not_the_newest() -> None:
    left_out = Version("update 03", "03" * 32)

    assert compare_fingerprint("03" * 32, (*VERSIONS, left_out)).verdict == "different"
    match = compare_fingerprint(NEWEST.fingerprint or "", (*VERSIONS, left_out))
    assert (match.verdict, match.version) == ("match", "update 02")


def test_text_that_can_not_be_a_fingerprint_says_so() -> None:
    letters = compare_fingerprint("8d44 hello", VERSIONS)
    long = compare_fingerprint((NEWEST.fingerprint or "") + "0", VERSIONS)

    assert (letters.verdict, letters.words) == (
        "not_a_fingerprint",
        "A fingerprint has only 0 to 9 and a to f.",
    )
    assert (long.verdict, long.words) == ("not_a_fingerprint", "This is too long: 65 of 64.")


def test_a_backup_without_updates_is_compared_with_its_original() -> None:
    wrong = compare_fingerprint("00", (ALONE,))
    right = compare_fingerprint("ab" * 32, (ALONE,))

    assert wrong.words == "This is not the original's. Check your typing first."
    assert right.detail == "The original is the version you saved this for."


def test_a_version_that_is_not_loaded_is_left_out() -> None:
    match = compare_fingerprint("ab" * 32, (ALONE, Version("update 01", None)))

    assert match.verdict == "match"


def test_without_an_opened_backup_nothing_can_be_compared() -> None:
    match = compare_fingerprint("8d44", ())

    assert match.verdict == "not_checked"
    assert match.words == "Open the backup first."
