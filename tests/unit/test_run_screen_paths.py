"""A path that is too long for its panel is broken between two names, as each system writes it."""

from __future__ import annotations

import pytest

from ethernity.app.desk.run_screen import _broken

_ON_WINDOWS = (
    "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\pytest-of-runneradmin\\pytest-0\\popen-gw2"
    "\\test_it_shows\\paper\\"
)


@pytest.mark.parametrize(
    ("width", "lines"),
    [
        (
            41,
            [
                "C:\\Users\\runneradmin\\AppData\\Local\\Temp\\",
                "pytest-of-runneradmin\\pytest-0\\popen-gw2\\",
                "test_it_shows\\paper\\",
            ],
        ),
        (
            30,
            [
                "C:\\Users\\runneradmin\\AppData\\",
                "Local\\Temp\\",
                "pytest-of-runneradmin\\",
                "pytest-0\\popen-gw2\\",
                "test_it_shows\\paper\\",
            ],
        ),
        (200, [_ON_WINDOWS]),
    ],
)
def test_a_windows_path_is_broken_after_a_backslash(width: int, lines: list[str]) -> None:
    assert _broken(_ON_WINDOWS, width) == lines


@pytest.mark.parametrize("sign", ["/", "\\"])
@pytest.mark.parametrize(
    ("path", "lines"),
    [
        # Between two names, also where a "-" comes later.
        ("/home/ada/a-b-c", ["/home/ada/", "a-b-c"]),
        # After a "-" where the name is too long for a line.
        ("/a/long-name-of-it/", ["/a/", "long-name-", "of-it/"]),
        # A name without one is cut, and the first sign does not stand alone.
        ("/" + "x" * 12 + "/new/", ["/" + "x" * 9, "xxx/new/"]),
        # A wide letter takes two columns.
        ("/a/" + "\u5bb6" * 6 + "/", ["/a/", "\u5bb6" * 5, "\u5bb6/"]),
    ],
)
def test_a_path_is_broken_alike_with_either_sign(path: str, lines: list[str], sign: str) -> None:
    signed = [line.replace("/", sign) for line in lines]

    assert _broken(path.replace("/", sign), 10) == signed


@pytest.mark.parametrize("width", range(2, 60))
def test_no_part_of_a_broken_path_is_lost(width: int) -> None:
    lines = _broken(_ON_WINDOWS, width)

    assert "".join(lines) == _ON_WINDOWS
    assert all(len(line) <= width for line in lines)
