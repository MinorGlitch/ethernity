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

from ethernity.encoding.varint import decode_uvarint, encode_uvarint


@pytest.mark.parametrize(
    "value,wire",
    [
        (0, b"\x00"),
        (1, b"\x01"),
        (127, b"\x7f"),
        (128, b"\x80\x01"),
        (255, b"\xff\x01"),
        (300, b"\xac\x02"),
        ((1 << 64) - 1, b"\xff" * 9 + b"\x01"),
    ],
)
def test_shortest_unsigned_varints(value: int, wire: bytes) -> None:
    assert encode_uvarint(value) == wire
    assert decode_uvarint(wire + b"suffix", 0) == (value, len(wire))


@pytest.mark.parametrize(
    "value,reason", [(-1, "non-negative"), (1 << 64, r"2\^64-1"), (True, "value must be an int")]
)
def test_invalid_values_cannot_be_encoded(value, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        encode_uvarint(value)


@pytest.mark.parametrize(
    "wire,start,reason",
    [
        (b"\x80\x00", 0, "overlong"),
        (b"\x80" * 9 + b"\x02", 0, "too large"),
        (b"\x80", 0, "truncated"),
        (b"\x01", -1, "start must be non-negative"),
    ],
)
def test_invalid_varints_are_rejected(wire, start, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        decode_uvarint(wire, start)
