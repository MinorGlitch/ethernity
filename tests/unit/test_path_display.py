# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import unicodedata
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest
from rich.cells import cell_len

from ethernity.tasks.file_summary import display_path
from ethernity.workflows.shared.paths import display_parent_path

FILENAME = "\u5fa9\u5143.pdf"
CJK_PATH = (
    "/tmp/\u5bb6\u65cf\u306e\u5927\u5207\u306a\u66f8\u985e/"
    f"\u5370\u5237\u3057\u305f\u5fa9\u5143\u7528\u306e\u6587\u66f8\u3068\u624b\u9806/2026/{FILENAME}"
)
EMOJI_PATH = "/tmp/" + "\U0001f4c1" * 30 + "/\U0001f511-kit.pdf"
JOINED_PATH = "/tmp/" + "\U0001f469\u200d\U0001f4bb" * 20 + "\u2764\ufe0f" * 20 + "/kit.pdf"
# macOS can hand out names with separate accents and Hangul vowels.
DECOMPOSED_PATH = unicodedata.normalize(
    "NFD", "/tmp/" + "\ubcf5\uad6c \ubb38\uc11c" * 8 + "/r\u00e9sum\u00e9/\ud0a4\ud2b8.pdf"
)
SKIN_TONE_PATH = "/tmp/" + "\U0001f44d\U0001f3fd" * 30 + "/kit.pdf"
# A terminal gives each soft hyphen a cell of its own.
SOFT_HYPHEN_PATH = "/tmp/" + "a\u00ad\u00ad" * 30 + "/kit.pdf"
LONG_PATH = "/tmp/long-folder-name/another-long-folder-name/document/kit.pdf"
ALPHABET = "abcdefghijklmnopqrstuvwxyz"


@pytest.mark.portability
class TestPathDisplay(unittest.TestCase):
    def test_display_parent_path_preserves_posix_string_style(self) -> None:
        self.assertEqual(display_parent_path("/tmp/out/qr_document.pdf"), "/tmp/out")

    def test_display_parent_path_preserves_windows_string_style(self) -> None:
        self.assertEqual(
            display_parent_path(r"C:\tmp\out\qr_document.pdf"),
            r"C:\tmp\out",
        )

    def test_display_parent_path_uses_host_style_for_path_objects(self) -> None:
        self.assertEqual(
            display_parent_path(Path("out") / "qr_document.pdf"),
            str(Path("out")),
        )


@pytest.mark.portability
@pytest.mark.parametrize(
    "home,path,expected",
    [
        (PurePosixPath("/home/alex"), "/home/alex", "~"),
        (PurePosixPath("/home/alex"), "/home/alex/docs/a.txt", "~/docs/a.txt"),
        (PurePosixPath("/home/alex"), "/home/alex-other/a.txt", "/home/alex-other/a.txt"),
        (PurePosixPath("/home/alex"), "docs/a.txt", "docs/a.txt"),
        (PurePosixPath("/home/alex"), r"/home/alex/a\b.txt", r"~/a\b.txt"),
        (PureWindowsPath("C:/Users/Alex"), r"C:\Users\Alex", "~"),
        (PureWindowsPath("C:/Users/Alex"), r"C:\Users\Alex\docs\a.txt", r"~\docs\a.txt"),
        (PureWindowsPath("C:/Users/Alex"), "c:/users/alex/docs/a.txt", r"~\docs\a.txt"),
        (
            PureWindowsPath("C:/Users/Alex"),
            r"C:\Users\Alex-other\a.txt",
            r"C:\Users\Alex-other\a.txt",
        ),
        (PureWindowsPath("C:/Users/Alex"), r"D:\Users\Alex\a.txt", r"D:\Users\Alex\a.txt"),
        (PureWindowsPath("//server/share/alex"), r"\\server\share\alex\a.txt", r"~\a.txt"),
    ],
)
def test_home_shortening_respects_path_flavour(monkeypatch, home, path, expected) -> None:
    monkeypatch.setattr(Path, "home", lambda: home)
    assert display_path(path) == expected


@pytest.mark.portability
def test_display_shortens_the_native_home_without_resolving_files(tmp_path, set_home) -> None:
    set_home(tmp_path)
    missing = tmp_path / "not-created" / "records.txt"
    assert display_path(missing) == str(Path("~") / "not-created" / "records.txt")
    assert not missing.exists()


@pytest.mark.portability
@pytest.mark.parametrize("limit", [0, 1, 3, 10, 24, 56])
def test_long_path_display_respects_length_limit(limit) -> None:
    path = "C:/another-drive/very-long-folder-name/another-directory/backup-documents.pdf"
    assert len(display_path(path, max_chars=limit)) <= limit


@pytest.mark.parametrize(
    "path,limit,expected",
    [
        (LONG_PATH, 3, "..."),
        (LONG_PATH, 4, "...f"),
        (LONG_PATH, 10, "/tm....pdf"),
        (LONG_PATH, 24, "/tmp/long-...ent/kit.pdf"),
        (LONG_PATH, 30, "/tmp/.../document/kit.pdf"),
        (ALPHABET, 0, ""),
        (ALPHABET, 2, ".."),
        (ALPHABET, 8, "ab...xyz"),
        pytest.param(
            Path("/var/tmp/Documents/projects/ethernity/config.toml"),
            40,
            str(Path("/var/.../ethernity/config.toml")),
            id="separator of this computer",
            marks=pytest.mark.portability,
        ),
    ],
)
def test_ascii_shortening(path: Path | str, limit: int, expected: str) -> None:
    assert display_path(path, max_chars=limit) == expected


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(CJK_PATH, id="CJK"),
        pytest.param(EMOJI_PATH, id="emoji"),
        pytest.param(JOINED_PATH, id="joined emoji"),
        pytest.param(DECOMPOSED_PATH, id="separate accents and vowels"),
        pytest.param(SKIN_TONE_PATH, id="skin tones"),
        pytest.param(SOFT_HYPHEN_PATH, id="soft hyphens"),
    ],
)
def test_paths_respect_the_limit_in_cells(path: str) -> None:
    limits = (*range(13), 24, 25, 40, 56)

    widths = {limit: cell_len(display_path(path, max_chars=limit)) for limit in limits}

    assert {limit: width for limit, width in widths.items() if width > limit} == {}


def test_wide_path_keeps_its_filename_when_folders_are_dropped() -> None:
    assert len(CJK_PATH) <= 40 < cell_len(CJK_PATH)
    assert display_path(CJK_PATH, max_chars=40) == f"/tmp/.../2026/{FILENAME}"


def test_wide_path_is_cut_between_whole_characters() -> None:
    folder = "\u66f8" * 20
    # 17 cells remain around the dots: 8 before them and 9 after.
    shown = display_path(f"/{folder}/a.pdf", max_chars=20)
    assert shown == "/\u66f8\u66f8\u66f8...\u66f8/a.pdf"


def test_decomposed_names_are_not_shortened_before_they_fill_the_limit() -> None:
    path = unicodedata.normalize("NFD", "/tmp/\ubcf5\uad6c\ubb38\uc11c/r\u00e9sum\u00e9.pdf")
    assert cell_len(path) == 24 < len(path)
    assert display_path(path, max_chars=24) == path


def test_joined_emoji_are_not_split() -> None:
    technologist = "\U0001f469\u200d\U0001f4bb"
    shown = display_path(f"/{technologist * 20}", max_chars=11)
    assert shown == f"/{technologist}...{technologist * 2}"
