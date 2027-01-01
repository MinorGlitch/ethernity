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

import unittest
import zlib
from dataclasses import replace
from typing import Any

from ethernity.core.bounds import (
    MAX_AUTH_CBOR_BYTES,
    MAX_MAIN_FRAME_DATA_BYTES,
    MAX_MAIN_FRAME_TOTAL,
    MAX_SHARD_CBOR_BYTES,
)
from ethernity.encoding.framing import (
    CRC_LEN,
    DOC_ID_LEN,
    Frame,
    FrameType,
    decode_frame,
    encode_frame,
)

AUTH_IS_ONE_FRAME = "AUTH payload must be a single-frame payload (index=0,total=1)"
SHARD_IS_ONE_FRAME = "KEY_DOCUMENT payload must be a single-frame payload (index=0,total=1)"

# Where these fields of an encoded frame begin. Every number before the data takes one byte here.
VERSION_AT = 2
TYPE_AT = 3
INDEX_AT = 12
DATA_AT = 15


def _frame(**changes: Any) -> Frame:
    frame = Frame(
        version=1,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=b"\x01" * DOC_ID_LEN,
        index=0,
        total=1,
        data=b"payload",
    )
    return replace(frame, **changes)


def _with_byte_flipped(encoded: bytes, at: int) -> bytes:
    changed = bytearray(encoded)
    changed[at] ^= 0xFF
    return bytes(changed)


def _with_field(encoded: bytes, at: int, value: bytes) -> bytes:
    """Put ``value`` in place of the byte at ``at``, with a checksum that fits."""

    body = encoded[:at] + value + encoded[at + 1 : -CRC_LEN]
    return body + zlib.crc32(body).to_bytes(CRC_LEN, "big")


class TestFraming(unittest.TestCase):
    def test_roundtrip(self) -> None:
        frame = _frame(data=bytes(range(256)))

        self.assertEqual(decode_frame(encode_frame(frame)), frame)

    def test_main_frame_data_accepts_exact_limit(self) -> None:
        frame = _frame(data=b"x" * MAX_MAIN_FRAME_DATA_BYTES)

        decoded = decode_frame(encode_frame(frame))

        self.assertTrue(decoded.data == frame.data, "the data came back changed")

    def test_max_index_and_total(self) -> None:
        """Test frame with large index and total values."""
        decoded = decode_frame(encode_frame(_frame(index=999, total=1000)))

        self.assertEqual(decoded.index, 999)
        self.assertEqual(decoded.total, 1000)

    def test_a_frame_that_breaks_a_rule_is_not_encoded(self) -> None:
        cases: list[tuple[str, dict[str, Any], str]] = [
            ("doc_id of one byte", {"doc_id": b"\x01"}, "doc_id must be 8 bytes"),
            ("negative version", {"version": -1}, "unsupported frame version: -1"),
            ("version True", {"version": True}, "unsupported frame version: True"),
            ("negative index", {"index": -1}, "index must be non-negative"),
            ("index equal to total", {"index": 2, "total": 2}, "index must be < total"),
            ("negative total", {"total": -1}, "total must be positive"),
            ("zero total", {"total": 0}, "total must be positive"),
            ("total True", {"total": True}, "total must be positive"),
            (
                "main total above the limit",
                {"total": MAX_MAIN_FRAME_TOTAL + 1, "data": b"x"},
                f"MAIN_DOCUMENT total exceeds MAX_MAIN_FRAME_TOTAL ({MAX_MAIN_FRAME_TOTAL}): "
                f"{MAX_MAIN_FRAME_TOTAL + 1}",
            ),
            (
                "main data above the limit",
                {"data": b"x" * (MAX_MAIN_FRAME_DATA_BYTES + 1)},
                f"MAIN_DOCUMENT data exceeds MAX_MAIN_FRAME_DATA_BYTES "
                f"({MAX_MAIN_FRAME_DATA_BYTES}): {MAX_MAIN_FRAME_DATA_BYTES + 1} bytes",
            ),
            (
                "auth data above the limit",
                {"frame_type": FrameType.AUTH, "data": b"a" * (MAX_AUTH_CBOR_BYTES + 1)},
                f"AUTH data exceeds MAX_AUTH_CBOR_BYTES ({MAX_AUTH_CBOR_BYTES}): "
                f"{MAX_AUTH_CBOR_BYTES + 1} bytes",
            ),
            (
                "shard data above the limit",
                {"frame_type": FrameType.KEY_DOCUMENT, "data": b"s" * (MAX_SHARD_CBOR_BYTES + 1)},
                f"KEY_DOCUMENT data exceeds MAX_SHARD_CBOR_BYTES ({MAX_SHARD_CBOR_BYTES}): "
                f"{MAX_SHARD_CBOR_BYTES + 1} bytes",
            ),
            (
                "auth in two frames",
                {"frame_type": FrameType.AUTH, "index": 1, "total": 2, "data": b"a"},
                AUTH_IS_ONE_FRAME,
            ),
            (
                "shard in two frames",
                {"frame_type": FrameType.KEY_DOCUMENT, "index": 1, "total": 2, "data": b"s"},
                SHARD_IS_ONE_FRAME,
            ),
        ]
        for name, changes, message in cases:
            with self.subTest(name):
                with self.assertRaises(ValueError) as refused:
                    encode_frame(_frame(**changes))
                self.assertEqual(str(refused.exception), message)

    def test_bytes_that_are_no_valid_frame_are_not_decoded(self) -> None:
        encoded = encode_frame(_frame())
        shard = encode_frame(_frame(frame_type=FrameType.KEY_DOCUMENT))
        first_of_two = encode_frame(_frame(total=2))
        middle = len(encoded) // 2
        cases: list[tuple[str, bytes, str]] = [
            ("nothing", b"", "frame too short"),
            ("only the magic", b"AP", "frame too short"),
            ("cut to 1 byte", encoded[:1], "frame too short"),
            ("cut to 5 bytes", encoded[:5], "frame too short"),
            ("cut in the doc_id", encoded[:10], "missing doc_id"),
            ("cut in the middle", encoded[:middle], "truncated varint"),
            ("other magic", b"\x00" + encoded[1:], "bad magic"),
            ("last checksum byte", _with_byte_flipped(encoded, -1), "crc mismatch"),
            ("last checksum byte of a shard", _with_byte_flipped(shard, -1), "crc mismatch"),
            ("a data byte", _with_byte_flipped(encoded, DATA_AT + 1), "crc mismatch"),
            (
                "version 2",
                _with_field(encoded, VERSION_AT, b"\x02"),
                "unsupported frame version: 2",
            ),
            ("unknown type", _with_field(encoded, TYPE_AT, b"\x00"), "unsupported frame type: 0"),
            (
                "overlong version",
                _with_field(encoded, VERSION_AT, b"\x81\x00"),
                "overlong varint",
            ),
            ("overlong index", _with_field(encoded, INDEX_AT, b"\x80\x00"), "overlong varint"),
            (
                "auth in two frames",
                _with_field(first_of_two, TYPE_AT, bytes([FrameType.AUTH])),
                AUTH_IS_ONE_FRAME,
            ),
            (
                "shard in two frames",
                _with_field(first_of_two, TYPE_AT, bytes([FrameType.KEY_DOCUMENT])),
                SHARD_IS_ONE_FRAME,
            ),
        ]
        for name, payload, message in cases:
            with self.subTest(name):
                with self.assertRaises(ValueError) as refused:
                    decode_frame(payload)
                self.assertEqual(str(refused.exception), message)


if __name__ == "__main__":
    unittest.main()
