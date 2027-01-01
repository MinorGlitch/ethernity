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

import pytest

from ethernity.encoding import fallback_text
from ethernity.encoding.fallback_text import (
    detect_fallback_section,
    filter_fallback_lines,
    parse_fallback_frame,
    split_fallback_sections,
)
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.fallback_text import fallback_section_title
from tests.support.backups import frame


def test_case_grouping_and_short_lines_survive_without_blanks() -> None:
    lines = ["yb fg", "YBNDR FGHJ KMNP", "ybndr-fghj-kmnp", "ybndr fghjk kmnpq", "yb"]
    assert filter_fallback_lines([lines[0], "", "   ", *lines[1:]]) == lines
    assert filter_fallback_lines(["yb"]) == ["yb"]


@pytest.mark.parametrize(
    "bad",
    ["ybndr 0123", "ybndr @#$%", "\N{KELVIN SIGN}", "---", "100000. ybnr fghj", "01 ybnr fghj"],
)
def test_invalid_lines_and_malformed_numbers_are_never_skipped(bad: str) -> None:
    with pytest.raises(ValueError, match="outside the z-base-32 alphabet"):
        parse_fallback_frame(["ybnr fghj", bad, "ybnr fghj"], label="fallback")


def test_rendered_line_number_prefix_is_ignored() -> None:
    lines = [f"{number}. ybnr fghj kmnp qrst" for number in ("01", "12", "10000", "50000")]
    lines.append("12.ybnr fghj kmnp qrst")
    assert filter_fallback_lines(lines) == ["ybnr fghj kmnp qrst"] * len(lines)


def test_single_line_and_grouped_text_at_the_reader_limits(monkeypatch) -> None:
    original = frame(b"edge")
    text = encode_zbase32(encode_frame(original))
    monkeypatch.setattr(fallback_text, "MAX_FALLBACK_LINES", 1)
    monkeypatch.setattr(fallback_text, "MAX_FALLBACK_NORMALIZED_CHARS", len(text))
    assert parse_fallback_frame([text], label="fallback") == original
    grouped = f"{text[:4]} {text[4:8]}-{text[8:]}"
    assert parse_fallback_frame([grouped], label="fallback") == original
    with pytest.raises(ValueError, match="MAX_FALLBACK_LINES"):
        parse_fallback_frame([text[:4], text[4:]], label="fallback")
    with pytest.raises(ValueError, match="MAX_FALLBACK_NORMALIZED_CHARS"):
        parse_fallback_frame([grouped + "y"], label="fallback")


def test_only_explicit_headers_mark_fallback_sections() -> None:
    title = fallback_section_title("  AUTH FRAME  ")
    assert title == "AUTH FRAME"
    assert detect_fallback_section(title) == "auth"
    assert fallback_section_title("  ") is None
    assert fallback_section_title(None) is None
    assert detect_fallback_section("=== MAIN FRAME ===") == "main"
    assert detect_fallback_section("Auth Frame:") == "auth"
    assert detect_fallback_section("Shard Frame") == "key"
    assert detect_fallback_section("Key Frame") == "key"
    assert detect_fallback_section("zzmain framezz") is None
    assert detect_fallback_section("\N{KELVIN SIGN}ey Frame") is None
    with pytest.raises(ValueError, match="before the first marked fallback section"):
        split_fallback_sections(["junk", "MAIN FRAME", "ybndr"])
