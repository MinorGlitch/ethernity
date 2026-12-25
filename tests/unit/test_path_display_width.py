"""Displayed paths are measured in terminal cells, not characters."""

from __future__ import annotations

import unicodedata

import pytest
from rich.cells import cell_len

from ethernity.tasks.file_summary import display_path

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


@pytest.mark.parametrize("limit", [*range(0, 13), 24, 25, 40, 56])
@pytest.mark.parametrize(
    "path", [CJK_PATH, EMOJI_PATH, JOINED_PATH, DECOMPOSED_PATH, SKIN_TONE_PATH]
)
def test_wide_paths_respect_the_limit_in_cells(path: str, limit: int) -> None:
    assert cell_len(display_path(path, max_chars=limit)) <= limit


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


@pytest.mark.parametrize(
    "limit,expected",
    [
        (3, "..."),
        (4, "...f"),
        (10, "/tm....pdf"),
        (24, "/tmp/long-...ent/kit.pdf"),
        (30, "/tmp/.../document/kit.pdf"),
    ],
)
def test_ascii_shortening(limit: int, expected: str) -> None:
    path = "/tmp/long-folder-name/another-long-folder-name/document/kit.pdf"
    assert display_path(path, max_chars=limit) == expected
