"""Names that are cut are still told apart, and all of a series are cut in one way."""

from __future__ import annotations

import pytest

from ethernity.app.desk.pictures import letters_of
from ethernity.app.desk.short_names import short_names

PHOTOS = [f"IMG_20240812_1530{at:02}_original.jpg" for at in range(1, 7)]
SCANS = [f"IMG_{at:04}-original.jpg" for at in range(1, 7)]
CONTRACTS = [f"Purchase agreement for the house, signed copy {at}.pdf" for at in range(1, 5)]
STATEMENTS = [f"bank-statement-2024-{at:02}.pdf" for at in range(1, 13)]
TAXES = [
    f"Tax return of {year} for {name}, final.pdf"
    for year in (2024, 2025)
    for name in ("Anna", "Boris")
]
REPORTS = [
    f"report-{of}-of-the-year-{year}-final.pdf"
    for of in ("tax", "bank")
    for year in (2023, 2024, 2025)
]


def cells(words: str) -> int:
    return sum(count for _, count in letters_of(words))


@pytest.mark.parametrize("names", [PHOTOS, SCANS, CONTRACTS, STATEMENTS, TAXES, REPORTS])
@pytest.mark.parametrize("room", range(9, 26))
def test_the_names_of_a_series_are_told_apart(names: list[str], room: int) -> None:
    short = short_names(names, [room] * len(names))
    assert len(set(short)) == len(names)
    assert all(cells(name) <= room for name in short)


@pytest.mark.parametrize("names", [PHOTOS, CONTRACTS, STATEMENTS, TAXES])
@pytest.mark.parametrize("more", [1, 6, 30])
def test_more_room_for_the_last_one_does_not_change_how_it_is_cut(
    names: list[str], more: int
) -> None:
    alike = short_names(names, [13] * len(names))
    assert short_names(names, [*[13] * (len(names) - 1), 13 + more]) == alike


def test_what_differs_in_the_middle_is_kept_with_what_is_before_it() -> None:
    short = short_names(PHOTOS, [14] * len(PHOTOS))
    assert short == [f"IMG_…2_15300{at}…" for at in range(1, 7)]
    # Where the end has room up to the part that differs, it is kept.
    assert short_names(PHOTOS, [18] * 6)[0] == "IMG_2…001_original"


def test_a_group_in_a_series_is_cut_around_its_own_part() -> None:
    """The years differ, but not in the first two. There the names of the people do."""

    names = [
        "Return of 2024 by Anna Petrova, checked and signed.pdf",
        "Return of 2024 by Boris Petrova, checked and signed.pdf",
        "Return of 2025 by Anna Petrova, checked and signed.pdf",
    ]
    short = short_names(names, [12] * 3)
    assert len(set(short)) == 3
    assert "nna" in short[0] and "ris" in short[1]


def test_a_part_of_a_series_is_cut_around_what_differs_in_it() -> None:
    """What all of them have in common is short. In two of them only a later number differs."""

    middles = ("05 notes", "06 edited", "07 2025", "08 2025", "09 contract", "10 IMG")
    names = [f"2023 2024 {middle} bank.txt" for middle in middles]
    short = short_names(names, [7] * len(names))
    assert len(set(short)) == len(names)
    assert "07" in short[2] and "08" in short[3]


@pytest.mark.parametrize("room", range(12, 33))
def test_a_series_that_differs_in_two_places_has_two_signs_at_most(room: int) -> None:
    short = short_names(REPORTS, [room] * len(REPORTS))
    assert len(set(short)) == len(REPORTS)
    assert all(name.count("…") <= 2 for name in short)
    assert len({name.count("…") for name in short}) == 1


@pytest.mark.parametrize("names", [REPORTS, STATEMENTS, TAXES])
@pytest.mark.parametrize("more", [1, 2, 3])
def test_names_are_cut_alike_in_rooms_that_are_nearly_the_same(names: list[str], more: int) -> None:
    room = 18
    rooms = [room + at % 2 * more for at in range(len(names))]
    assert short_names(names, rooms) == short_names(names, [room] * len(names))


def test_numbers_in_unlike_places_do_not_change_how_a_series_is_cut() -> None:
    """They differ in the first letters. A room with one cell more would show one letter more."""

    names = [f"{year}-statement-of-the-savings-account.pdf" for year in (2021, 2022, 2023)]
    assert short_names(names, [22, 23, 24]) == [
        f"{year}-statement-of-the…" for year in (2021, 2022, 2023)
    ]


def test_a_name_that_lacks_only_its_kind_has_no_sign() -> None:
    """The kind is printed on the paper."""

    assert short_names(["life-insurance.pdf", "will.pdf"], [14, 14]) == [
        "life-insurance",
        "will.pdf",
    ]


def test_two_series_are_told_from_each_other() -> None:
    """Both are cut to "Tax re…for Anna, final" when nobody looks at the other one."""

    short = short_names(TAXES, [22] * 4)
    assert [("2024" in name, "Anna" in name) for name in short] == [
        (True, True),
        (True, False),
        (False, True),
        (False, False),
    ]


def test_unlike_names_have_all_of_their_own_room() -> None:
    names = ["gpg-secret-key.asc", "recovery-codes.txt", "will-of-2026-with-notes.pdf"]
    assert short_names(names, [12, 12, 16]) == ["gpg-secret-…", "recovery-co…", "will-of-2026-wi…"]


def test_names_that_differ_only_in_their_kind_are_cut_alike() -> None:
    """The kind is printed on the paper."""

    names = [f"seed-phrase-of-the-family.{kind}" for kind in ("txt", "pdf", "docx")]
    assert set(short_names(names, [14, 14, 20])) == {"seed-phrase-o…"}


@pytest.mark.parametrize("room", range(-2, 9))
def test_with_hardly_any_room_the_names_still_fit(room: int) -> None:
    for names in (PHOTOS, CONTRACTS, TAXES, ["a.txt", "a.TXT"], [".profile", ".profile"]):
        assert all(cells(name) <= max(0, room) for name in short_names(names, [room] * len(names)))


def test_no_names_need_no_room() -> None:
    assert short_names([], []) == []
