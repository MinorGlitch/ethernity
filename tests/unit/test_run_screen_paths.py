"""A path that is too long for its panel is broken between two names, as each system writes it."""

from __future__ import annotations

from ethernity.app.desk.run_screen import _broken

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
