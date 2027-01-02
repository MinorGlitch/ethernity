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

from dataclasses import replace

import pytest

from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES, MAX_MAIN_FRAME_TOTAL
from ethernity.encoding.chunking import (
    chunk_payload,
    fallback_lines_to_frame,
    reassemble_payload,
)
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import (
    decode_fallback_lines,
    decode_zbase32,
    encode_zbase32,
)
from ethernity.render.fallback_text import format_zbase32_lines

DOC_ID = b"\x10" * DOC_ID_LEN
SINGLE = Frame(1, FrameType.MAIN_DOCUMENT, DOC_ID, 0, 1, b"payload")


def _chunks(payload: bytes, size: int) -> list[Frame]:
    return chunk_payload(
        payload, doc_id=DOC_ID, frame_type=FrameType.MAIN_DOCUMENT, chunk_size=size
    )


def test_zbase32_roundtrip() -> None:
    for payload in (b"\x00", b"\x01\x02\x03\x04\x05", b"hello world", bytes(range(1, 32))):
        assert decode_zbase32(encode_zbase32(payload)) == payload


def test_fallback_roundtrip() -> None:
    encoded = encode_zbase32(encode_frame(SINGLE))
    for width in (40, 80, 120):
        lines = format_zbase32_lines(encoded, group_size=4, line_length=width, line_count=None)
        assert fallback_lines_to_frame(lines) == SINGLE


def test_fallback_line_limit() -> None:
    encoded = encode_zbase32(encode_frame(SINGLE))
    lines = format_zbase32_lines(encoded, group_size=4, line_length=80, line_count=10)
    assert fallback_lines_to_frame(lines) == SINGLE
    with pytest.raises(ValueError):
        format_zbase32_lines(encode_zbase32(b"A" * 200), group_size=4, line_length=20, line_count=1)


def test_decorated_zbase32() -> None:
    encoded = encode_zbase32(b"abc123")
    pairs = [encoded[i : i + 2] for i in range(0, len(encoded), 2)]
    assert decode_fallback_lines([" \n".join(pairs)]) == b"abc123"
    assert decode_zbase32("-".join(pairs).upper()) == b"abc123"


def test_rejects_noncanonical_bits_and_non_ascii_confusables() -> None:
    with pytest.raises(ValueError, match="nonzero unused tail bits"):
        decode_zbase32("yb")
    with pytest.raises(ValueError, match="invalid z-base-32 character"):
        decode_zbase32("\N{KELVIN SIGN}")


@pytest.mark.parametrize(
    "payload,width",
    [
        (b"X", 10),
        (b"exactly64b" * 6 + b"1234", 64),
        (b"0123456789" * 50, 64),
        (b"A" * 10, 6),
        (b"X" * 1024**2, 65536),
    ],
    ids=["single-byte", "exact-fit", "several", "balanced", "large"],
)
def test_chunks_are_balanced_and_reassemble_exactly(payload, width) -> None:
    frames = _chunks(payload, width)
    sizes = [len(frame.data) for frame in frames]
    assert len(frames) == (len(payload) + width - 1) // width
    assert max(sizes) <= width
    assert max(sizes) - min(sizes) <= 1
    assert b"".join(frame.data for frame in frames) == payload
    assert reassemble_payload(frames) == payload


def test_reassembly_orders_single_byte_chunks_and_ignores_identical_duplicates() -> None:
    frames = _chunks(b"abcde", 1)
    assert [f.data for f in frames] == [b"a", b"b", b"c", b"d", b"e"]
    shuffled = [frames[i] for i in (2, 4, 0, 3, 1)]
    assert reassemble_payload(shuffled) == b"abcde"
    assert reassemble_payload([frames[0], *frames]) == b"abcde"
    with pytest.raises(ValueError, match="duplicate"):
        reassemble_payload([frames[0], replace(frames[0], data=b"z")])


def test_reassembly_needs_every_frame() -> None:
    frames = _chunks(b"0123456789" * 20, 32)
    with pytest.raises(ValueError, match="no frames"):
        reassemble_payload([])
    with pytest.raises(ValueError):
        reassemble_payload(frames[:-1])


def test_reassembly_requires_matching_version_and_document_id() -> None:
    first, second = _chunks(b"abcd", 2)
    with pytest.raises(ValueError, match="version"):
        reassemble_payload([first, replace(second, version=2)])
    with pytest.raises(ValueError):
        reassemble_payload([replace(first, doc_id=b"\x99" * DOC_ID_LEN), second])
    with pytest.raises(ValueError, match="doc_id must be"):
        reassemble_payload([first, second], expected_doc_id=b"")


@pytest.mark.parametrize("kind", [FrameType.AUTH, FrameType.KEY_DOCUMENT])
def test_auth_and_key_documents_use_a_single_frame(kind) -> None:
    (frame,) = chunk_payload(b"ab", doc_id=DOC_ID, frame_type=kind, chunk_size=8)
    assert (frame.index, frame.total) == (0, 1)
    with pytest.raises(ValueError, match="single-frame"):
        chunk_payload(b"ab", doc_id=DOC_ID, frame_type=kind, chunk_size=1)
    with pytest.raises(ValueError, match="MAIN_DOCUMENT"):
        reassemble_payload([frame])


def test_chunking_requires_data_and_valid_identifier() -> None:
    with pytest.raises(ValueError, match="empty"):
        _chunks(b"", 10)
    with pytest.raises(ValueError, match="doc_id"):
        chunk_payload(
            b"data", doc_id=DOC_ID[:-1], frame_type=FrameType.MAIN_DOCUMENT, chunk_size=10
        )


@pytest.mark.parametrize("width", [0, -1])
def test_chunk_width_must_be_positive(width) -> None:
    with pytest.raises(ValueError, match="positive"):
        _chunks(b"data", width)


def test_chunk_payload_rejects_main_total_bound_overflow() -> None:
    with pytest.raises(ValueError, match="MAX_MAIN_FRAME_TOTAL"):
        _chunks(b"x" * (MAX_MAIN_FRAME_TOTAL + 1), 1)


def test_reassemble_rejects_ciphertext_bound_overflow() -> None:
    half = MAX_CIPHERTEXT_BYTES // 2
    frames = [
        replace(SINGLE, total=2, data=b"a" * (half + 1)),
        replace(SINGLE, total=2, index=1, data=b"b" * half),
    ]
    with pytest.raises(ValueError, match="MAX_CIPHERTEXT_BYTES"):
        reassemble_payload(frames)
