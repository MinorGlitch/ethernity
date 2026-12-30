"""Themes: a few colours from ours, from a file of the user, and what is wrong with a file."""

import os
import sys
from pathlib import Path

import pytest

from ethernity.app.desk import palettes
from ethernity.app.desk.palettes import Palette, ThemeError
from ethernity.config.paths import DEFAULT_CONFIG_PATH, RESOURCES_ROOT

SMALLEST = 'background = "#101010"\nforeground = "#eeeeee"\n'


def _written(folder: Path, text: str, name: str = "mine") -> Path:
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.toml").write_text(text, encoding="utf-8")
    return folder


def test_the_ready_made_themes_have_every_colour() -> None:
    files = {path.stem for path in (RESOURCES_ROOT / "themes").iterdir()}

    assert files == set(palettes.READY_MADE)
    for name in palettes.READY_MADE:
        assert None not in palettes.find(name, Path("unused"))


def test_the_settings_file_names_every_theme() -> None:
    shipped = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    comment = shipped.split("[ui]")[1].split("theme =")[0]

    assert all(f" {name}" in comment for name in palettes.names())


def test_a_file_needs_only_two_colours(tmp_path: Path) -> None:
    folder = _written(tmp_path, SMALLEST + 'cursor = "whatever"\n')

    assert palettes.find("mine", folder) == Palette("#101010", "#eeeeee")


def test_a_colour_that_is_left_out_has_a_stand_in() -> None:
    ground = {"background": "#000000", "foreground": "#ffffff"}
    numbered = {f"color{number}": f"#{number}{number}0000" for number in range(16) if number < 10}
    found = palettes.from_colours({**ground, **numbered})

    assert (found.red, found.green, found.blue) == ("#110000", "#220000", "#440000")
    assert (found.orange, found.magenta, found.cyan) == ("#330000", "#550000", "#660000")
    assert (found.accent, found.second, found.key) == ("#440000", "#550000", "#330000")

    named = palettes.from_colours({**ground, **numbered, "red": "#ff0000", "yellow": "#ffff00"})
    assert (named.red, named.orange) == ("#ff0000", "#ffff00")


@pytest.mark.parametrize(
    "text,reason",
    [
        ('foreground = "#eeeeee"\n', "background is missing"),
        ('background = "#eeeeee"\n', "foreground is missing"),
        ('background = "blue"\nforeground = "#eeeeee"\n', "background must look like #1e1e2e"),
        (SMALLEST + "red = 3\n", "red must look like #1e1e2e"),
        (SMALLEST + 'red = "#ff0000\\n"\n', "red must look like #1e1e2e"),
        (SMALLEST + "red = { a = 1 }\n", "red must look like #1e1e2e"),
        ("background\n", "line 1"),
        (SMALLEST + "a = " + "[" * 5000 + "\n", "it is nested too deeply"),
        ("#" * 16400, "it is too large"),
        ("", "background is missing"),
    ],
)
def test_a_wrong_file_is_refused_in_one_line(tmp_path: Path, text: str, reason: str) -> None:
    with pytest.raises(ThemeError) as refused:
        palettes.find("mine", _written(tmp_path, text))

    words = str(refused.value)
    assert words.startswith("The theme mine can't be used: ") and reason in words
    assert words.isprintable()


def test_a_file_that_is_not_text_is_refused(tmp_path: Path) -> None:
    (tmp_path / "mine.toml").write_bytes(b"\xff\xfe\x00")

    with pytest.raises(ThemeError, match="it is not text"):
        palettes.find("mine", tmp_path)


def test_a_file_can_begin_with_the_mark_that_some_editors_write(tmp_path: Path) -> None:
    (tmp_path / "mine.toml").write_text(SMALLEST, encoding="utf-8-sig")

    assert palettes.find("mine", tmp_path) == Palette("#101010", "#eeeeee")


@pytest.mark.parametrize("name", ["x" * 5000, "x" * 200])
def test_a_long_name_or_reason_is_shortened(tmp_path: Path, name: str) -> None:
    _written(tmp_path, f"{SMALLEST}a = {'1' * 5000}\n")
    most = palettes._MOST_LETTERS

    for theme in (name, "mine"):
        with pytest.raises(ThemeError) as refused:
            palettes.find(theme, tmp_path)
        words = str(refused.value)
        assert "..." in words and "x" * most not in words
        # The reason can be in the words of the system, and those of Windows are long.
        around = len("The theme  can't be used: .")
        assert len(words) <= around + min(len(theme), most) + most


def test_a_folder_in_place_of_a_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "mine.toml").mkdir()

    with pytest.raises(ThemeError, match="it is not a file"):
        palettes.find("mine", tmp_path)
    assert "mine" not in palettes.names(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such files")
def test_nothing_waits_for_a_pipe_or_needs_a_right_to_read(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe.toml")
    (tmp_path / "zeros.toml").symlink_to("/dev/zero")
    (tmp_path / "gone.toml").symlink_to(tmp_path / "nowhere")
    (tmp_path / "round.toml").symlink_to(tmp_path / "round.toml")

    for name in ("pipe", "zeros", "gone", "round"):
        with pytest.raises(ThemeError):
            palettes.find(name, tmp_path)
    assert palettes.names(tmp_path) == palettes.names()


@pytest.mark.parametrize(
    "name",
    ["", ".", "..", "../mine", "/etc/passwd", "a/mine", "mine/", ".hidden", " mine", "mine\x00"]
    + ["mine\n", "\x1b[31mred", "\ud800", "x" * 5000],
)
def test_a_name_never_leads_to_another_folder(tmp_path: Path, name: str) -> None:
    _written(tmp_path, SMALLEST)
    folder = _written(tmp_path / "themes", SMALLEST)

    with pytest.raises(ThemeError) as refused:
        palettes.find(name, folder)

    assert str(refused.value).isprintable()


def test_a_theme_that_is_not_there_is_named(tmp_path: Path) -> None:
    with pytest.raises(ThemeError, match="There is no theme mine, so this is the usual look[.]"):
        palettes.find("mine", tmp_path / "themes")


def test_our_names_count_before_those_of_files(tmp_path: Path) -> None:
    for name in ("nord", "Terminal", "ethernity", "zebra", "apple, red", " odd"):
        _written(tmp_path, SMALLEST, name)
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")

    ours = ("ethernity", *palettes.READY_MADE, "terminal")
    assert palettes.names() == ours
    assert palettes.names(tmp_path) == (*ours, "apple, red", "zebra")
    assert palettes.names(tmp_path, terminal_theme=False)[len(ours) - 1 :] == (
        "apple, red",
        "zebra",
    )
    assert palettes.names(tmp_path / "nowhere") == ours
    assert palettes.find("Nord", tmp_path) == palettes.find("nord", tmp_path)
    assert palettes.find("nord", tmp_path).background == "#2e3440"
