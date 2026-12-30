"""Names and paths that are too long for their room.

Names that are cut are still told apart, and all of a series are cut in one way. A path is broken
between two names, as each system writes it.
"""

from __future__ import annotations

import pytest

from ethernity.app.desk.pictures.canvas import letters_of
from ethernity.app.desk.screens.run import _broken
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
SERIES = {
    "photos": PHOTOS,
    "scans": SCANS,
    "contracts": CONTRACTS,
    "statements": STATEMENTS,
    "taxes": TAXES,
    "reports": REPORTS,
}


def cells(words: str) -> int:
    return sum(count for _, count in letters_of(words))


@pytest.mark.parametrize("series", SERIES)
def test_the_names_of_a_series_are_told_apart(series: str) -> None:
    names = SERIES[series]
    wrong = []
    for room in range(9, 26):
        short = short_names(names, [room] * len(names))
        if len(set(short)) != len(names):
            wrong.append(f"some look the same in {room} cells: {short}")
        if any(cells(name) > room for name in short):
            wrong.append(f"some are too long for {room} cells: {short}")

    assert not wrong, "\n".join(wrong)


def test_more_room_for_the_last_one_does_not_change_how_it_is_cut() -> None:
    wrong = []
    for series in ("photos", "contracts", "statements", "taxes"):
        names = SERIES[series]
        alike = short_names(names, [13] * len(names))
        for more in (1, 6, 30):
            short = short_names(names, [*[13] * (len(names) - 1), 13 + more])
            if short != alike:
                wrong.append(f"{series} with {more} more: {short}, not {alike}")

    assert not wrong, "\n".join(wrong)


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


def test_a_series_that_differs_in_two_places_has_two_signs_at_most() -> None:
    wrong = []
    for room in range(12, 33):
        short = short_names(REPORTS, [room] * len(REPORTS))
        signs = [name.count("…") for name in short]
        if len(set(short)) != len(REPORTS):
            wrong.append(f"some look the same in {room} cells: {short}")
        if max(signs) > 2:
            wrong.append(f"more than two signs in {room} cells: {short}")
        if len(set(signs)) != 1:
            wrong.append(f"not all have as many signs in {room} cells: {short}")

    assert not wrong, "\n".join(wrong)


def test_names_are_cut_alike_in_rooms_that_are_nearly_the_same() -> None:
    room = 18
    wrong = []
    for series in ("reports", "statements", "taxes"):
        names = SERIES[series]
        alike = short_names(names, [room] * len(names))
        for more in (1, 2, 3):
            short = short_names(names, [room + at % 2 * more for at in range(len(names))])
            if short != alike:
                wrong.append(f"{series} with {more} more: {short}, not {alike}")

    assert not wrong, "\n".join(wrong)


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


def test_with_hardly_any_room_the_names_still_fit() -> None:
    wrong = []
    for room in range(-2, 9):
        for names in (PHOTOS, CONTRACTS, TAXES, ["a.txt", "a.TXT"], [".profile", ".profile"]):
            short = short_names(names, [room] * len(names))
            if any(cells(name) > max(0, room) for name in short):
                wrong.append(f"{names} in {room} cells: {short}")

    assert not wrong, "\n".join(wrong)


def test_no_names_need_no_room() -> None:
    assert short_names([], []) == []


_ON_WINDOWS = (
    "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\pytest-of-runneradmin\\pytest-0\\popen-gw2"
    "\\test_it_shows\\paper\\"
)


def test_a_windows_path_is_broken_after_a_backslash() -> None:
    expected = {
        41: [
            "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\",
            "pytest-of-runneradmin\\pytest-0\\popen-gw2\\",
            "test_it_shows\\paper\\",
        ],
        30: [
            "C:\\Users\\runneradmin\\AppData\\",
            "Local\\Temp\\",
            "pytest-of-runneradmin\\",
            "pytest-0\\popen-gw2\\",
            "test_it_shows\\paper\\",
        ],
        200: [_ON_WINDOWS],
    }
    wrong = []
    for width, lines in expected.items():
        broken = _broken(_ON_WINDOWS, width)
        if broken != lines:
            wrong.append(f"in {width} cells: {broken}, not {lines}")

    assert not wrong, "\n".join(wrong)


def test_a_path_is_broken_alike_with_either_sign() -> None:
    expected = {
        # Between two names, also where a "-" comes later.
        "/home/ada/a-b-c": ["/home/ada/", "a-b-c"],
        # After a "-" where the name is too long for a line.
        "/a/long-name-of-it/": ["/a/", "long-name-", "of-it/"],
        # A name without one is cut, and the first sign does not stand alone.
        "/" + "x" * 12 + "/new/": ["/" + "x" * 9, "xxx/new/"],
        # A wide letter takes two columns.
        "/a/" + "\u5bb6" * 6 + "/": ["/a/", "\u5bb6" * 5, "\u5bb6/"],
    }
    wrong = []
    for path, lines in expected.items():
        for sign in ("/", "\\"):
            broken = _broken(path.replace("/", sign), 10)
            signed = [line.replace("/", sign) for line in lines]
            if broken != signed:
                wrong.append(f"{path} with {sign}: {broken}, not {signed}")

    assert not wrong, "\n".join(wrong)


def test_no_part_of_a_broken_path_is_lost() -> None:
    wrong = []
    for width in range(2, 60):
        lines = _broken(_ON_WINDOWS, width)
        if "".join(lines) != _ON_WINDOWS:
            wrong.append(f"a part is lost in {width} cells: {lines}")
        if any(len(line) > width for line in lines):
            wrong.append(f"a line is too long for {width} cells: {lines}")

    assert not wrong, "\n".join(wrong)
