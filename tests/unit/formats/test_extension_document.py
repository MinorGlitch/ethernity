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

import gzip
import hashlib
from dataclasses import replace

import pytest

from ethernity.core.bounds import (
    MAX_DECOMPRESSED_PAYLOAD_BYTES,
    MAX_JS_SAFE_INTEGER,
    MAX_MANIFEST_CBOR_BYTES,
)
from ethernity.encoding.cbor import dumps_deterministic
from ethernity.encoding.varint import encode_uvarint
from ethernity.formats.document_codec import (
    MAGIC,
    decode_backup_document,
    decode_document,
    decode_extension_document,
    encode_extension_document,
)
from ethernity.formats.extension_constants import (
    CHUNK_ALGORITHM_FASTCDC,
    CHUNK_CODEC_GZIP,
    CHUNK_CODEC_RAW,
)
from ethernity.formats.extension_document import (
    ExtensionChunkingProfile,
    ExtensionChunkRecord,
    ExtensionChunkRef,
    ExtensionDocument,
    ExtensionFile,
    ExtensionHeader,
    build_extension_header,
    derive_chain_id,
)
from tests.support.backups import CHUNKING

TEST_DOC_HASH = b"\x22" * 32
TEST_ROOT_DOC_HASH = b"\x33" * 32
PREFIX = MAGIC + b"\x02\x02"


def _header(index: int = 1, created_at: int = 123) -> ExtensionHeader:
    return build_extension_header(
        index=index,
        parent_doc_hash=TEST_DOC_HASH,
        root_doc_hash=TEST_ROOT_DOC_HASH,
        chunking=CHUNKING,
        created_at=created_at,
    )


def _chunk(data: bytes) -> ExtensionChunkRecord:
    return ExtensionChunkRecord(
        chunk_id=hashlib.sha256(data).digest(), codec=CHUNK_CODEC_RAW, raw_len=len(data), data=data
    )


@pytest.fixture
def document() -> ExtensionDocument:
    chunk = _chunk(b"hello extension")
    file = ExtensionFile(
        path="docs/update.txt",
        size=chunk.raw_len,
        sha256=chunk.chunk_id,
        mtime=1,
        chunk_refs=(ExtensionChunkRef(chunk.chunk_id, chunk.raw_len),),
    )
    return ExtensionDocument(_header(), (file,), (chunk,))


def _section(data: bytes) -> bytes:
    return encode_uvarint(len(data)) + data


def _encode_sections(header, body) -> bytes:
    """Frame the maps directly so invalid fields reach the decoder."""
    return PREFIX + _section(dumps_deterministic(header)) + _section(dumps_deterministic(body))


def _overlong_uvarint(value: int) -> bytes:
    encoded = encode_uvarint(value)
    return encoded[:-1] + bytes((encoded[-1] | 0x80, 0))


def test_extension_decoder_rejects_file_ancestor_paths(document, subtests) -> None:
    header, body = document.to_cbor_sections()
    template = body[1][0]
    for ancestor, descendant in (("a", "a/b"), ("caf\u00e9", "cafe\u0301/file")):
        with subtests.test(ancestor=ancestor, descendant=descendant):
            body[1] = [[ancestor, *template[1:]], [descendant, *template[1:]]]
            with pytest.raises(ValueError, match="ancestor of file"):
                ExtensionDocument.decode(_encode_sections(header, body))


@pytest.mark.parametrize("difference", [-1, 1])
def test_decoder_rejects_file_size_that_disagrees_with_chunk_refs(document, difference) -> None:
    header, body = document.to_cbor_sections()
    body[1][0][1] += difference
    with pytest.raises(ValueError, match="chunk_refs must sum to file size"):
        ExtensionDocument.decode(_encode_sections(header, body))


def test_extension_index_stops_at_complete_chain_limit() -> None:
    assert _header(127).index == 127
    with pytest.raises(ValueError, match="MAX_EXTENSION_INDEX"):
        _header(128)


def test_extension_timestamps_must_be_javascript_safe_integers(document) -> None:
    outside = MAX_JS_SAFE_INTEGER + 1
    with pytest.raises(ValueError, match="JavaScript safe integer range"):
        _header(created_at=outside)
    with pytest.raises(ValueError, match="JavaScript safe integer range"):
        replace(document.files[0], mtime=-outside)


def test_decode_enforces_remaining_chain_chunk_budget_before_decompression(document) -> None:
    encoded = document.encode()
    with pytest.raises(ValueError, match="remaining chain decoded-chunk budget"):
        decode_extension_document(encoded, max_inline_chunk_bytes=1)


def test_chain_id_derivation_matches_deterministic_vector() -> None:
    assert derive_chain_id(bytes(range(32))).hex() == (
        "787dedb7d7af8b647e234457dc72c8d6217198c7e4a15606dd6c5c6ab9ed7a21"
    )


def test_known_chunks_must_be_referenced_without_being_inlined(document) -> None:
    (chunk,) = document.chunks
    known = {chunk.chunk_id: chunk.data}
    reused = replace(document, chunks=())
    assert [
        (file.path, data) for file, data in reused.reconstruct_files(available_chunks=known)
    ] == [("docs/update.txt", chunk.data)]
    with pytest.raises(ValueError, match="newly introduced"):
        document.reconstruct_files(available_chunks=known)


def test_reconstruct_rejects_mismatched_chunk_refs(document) -> None:
    first, second = _chunk(b"abcd"), _chunk(b"efgh")
    file = replace(
        document.files[0],
        size=8,
        sha256=hashlib.sha256(b"abcdefgh").digest(),
        chunk_refs=(ExtensionChunkRef(first.chunk_id, 4), ExtensionChunkRef(second.chunk_id, 4)),
    )
    chunks = tuple(sorted((first, second), key=lambda chunk: chunk.chunk_id))
    update = replace(document, files=(file,), chunks=chunks)

    with pytest.raises(ValueError, match="locked chunking profile"):
        update.reconstruct_files()


def test_header_omits_removed_fields_and_rejects_draft_and_unknown_keys(subtests) -> None:
    header = _header().to_cbor()
    assert set(header) == {2, 4, 5, 7, 10, 13}
    for key, value in ((1, None), (11, None), (12, None), (99, "unexpected")):
        with subtests.test(key=key), pytest.raises(ValueError, match="unknown keys"):
            ExtensionHeader.from_cbor({**header, key: value})


def test_decode_rejects_header_without_required_mode(document) -> None:
    header, body = document.to_cbor_sections()
    del header[13]
    with pytest.raises(ValueError, match="extension header 13 is required"):
        ExtensionDocument.decode(_encode_sections(header, body))


@pytest.mark.parametrize(
    "extra", [{True: 1}, {"unexpected": 1, b"other": 2}], ids=["bool", "mixed"]
)
def test_rejects_non_integer_header_keys(document, extra) -> None:
    header, body = document.to_cbor_sections()
    with pytest.raises(ValueError, match="keys must be integers"):
        ExtensionDocument.decode(_encode_sections(header | extra, body))


def test_rejects_unsupported_chunking_algorithm() -> None:
    with pytest.raises(ValueError, match="CHUNK_ALGORITHM_FASTCDC"):
        replace(CHUNKING, algorithm_id=999)


def test_accepts_custom_chunking_profile() -> None:
    profile = ExtensionChunkingProfile(
        algorithm_id=CHUNK_ALGORITHM_FASTCDC,
        target_size=32 * 1024,
        min_size=8 * 1024,
        max_size=128 * 1024,
    )
    assert ExtensionChunkingProfile.from_cbor(profile.to_cbor()) == profile


def test_rejects_invalid_chunking_profile_sizes(subtests) -> None:
    cases = (
        (4 * 1024, 2 * 1024, 64 * 1024, ">= 4096"),
        (
            16 * 1024,
            4 * 1024,
            MAX_DECOMPRESSED_PAYLOAD_BYTES + 1,
            "<= MAX_DECOMPRESSED_PAYLOAD_BYTES",
        ),
        (4 * 1024, 8 * 1024, 64 * 1024, "min_size <= target_size <= max_size"),
    )
    for target, low, high, error in cases:
        with (
            subtests.test(target=target, low=low, high=high),
            pytest.raises(ValueError, match=error),
        ):
            replace(CHUNKING, target_size=target, min_size=low, max_size=high)


def test_rejects_unknown_body_keys(document) -> None:
    header, body = document.to_cbor_sections()
    body[99] = "unexpected"
    with pytest.raises(ValueError, match="unknown keys"):
        ExtensionDocument.decode(_encode_sections(header, body))


def test_reconstruct_rejects_invalid_gzip_chunks(document, subtests) -> None:
    (chunk,) = document.chunks
    compressed = gzip.compress(chunk.data, mtime=0)
    for data, length, error in (
        (compressed + b"tail", chunk.raw_len, "trailing"),
        (compressed[:-2], chunk.raw_len, "invalid gzip chunk"),
        (compressed, chunk.raw_len + 1, "decoded chunk length does not match raw_len"),
    ):
        with subtests.test(error=error):
            bad = replace(chunk, codec=CHUNK_CODEC_GZIP, raw_len=length, data=data)
            update = replace(document, chunks=(bad,))
            with pytest.raises(ValueError, match=error):
                update.reconstruct_files()


def test_encode_rejects_raw_chunk_length_mismatch(document) -> None:
    (chunk,) = document.chunks
    update = replace(document, chunks=(replace(chunk, raw_len=chunk.raw_len + 1),))
    with pytest.raises(ValueError, match="raw extension chunk data length must equal raw_len"):
        update.encode()


def test_decode_rejects_chunk_raw_len_over_payload_bound_before_decompression(document) -> None:
    header, body = document.to_cbor_sections()
    chunk_id = body[2][0][0]
    body[2] = [
        [
            chunk_id,
            CHUNK_CODEC_GZIP,
            MAX_DECOMPRESSED_PAYLOAD_BYTES + 1,
            gzip.compress(b"x", mtime=0),
        ]
    ]

    with pytest.raises(
        ValueError, match="extension chunk raw_len exceeds MAX_DECOMPRESSED_PAYLOAD_BYTES"
    ):
        ExtensionDocument.decode(_encode_sections(header, body))


def test_decode_rejects_aggregate_inline_chunk_raw_len_over_payload_bound(document) -> None:
    header, body = document.to_cbor_sections()
    raw_len = MAX_DECOMPRESSED_PAYLOAD_BYTES // 2 + 1
    body[2] = [
        [b"\x11" * 32, CHUNK_CODEC_GZIP, raw_len, gzip.compress(b"x", mtime=0)],
        [b"\x22" * 32, CHUNK_CODEC_GZIP, raw_len, gzip.compress(b"y", mtime=0)],
    ]
    with pytest.raises(
        ValueError, match="extension inline chunk bytes exceed MAX_DECOMPRESSED_PAYLOAD_BYTES"
    ):
        ExtensionDocument.decode(_encode_sections(header, body))


def test_rejects_unordered_files(document) -> None:
    (file,) = document.files
    unordered = (replace(file, path="z.txt"), replace(file, path="a.txt"))
    with pytest.raises(ValueError, match="ordered by normalized path"):
        replace(document, files=unordered)


def test_rejects_inline_chunks_unused_by_same_document(document) -> None:
    chunks = sorted((*document.chunks, _chunk(b"unused")), key=lambda c: c.chunk_id)
    with pytest.raises(ValueError, match="inline chunks must be referenced"):
        replace(document, chunks=tuple(chunks))


def test_decode_rejects_duplicate_chunk_ids_in_body(document) -> None:
    header, body = document.to_cbor_sections()
    body[2] = [*body[2], body[2][0]]
    with pytest.raises(ValueError, match="duplicate extension chunk_id"):
        ExtensionDocument.decode(_encode_sections(header, body))


def test_decode_rejects_empty_files_array() -> None:
    with pytest.raises(ValueError, match="extension body files"):
        ExtensionDocument.decode(_encode_sections(_header().to_cbor(), {1: [], 2: []}))


@pytest.mark.parametrize(
    "start, reason",
    [
        (b"ZZ\x02\x02", "invalid document magic"),
        (MAGIC + b"\x03\x02", "unsupported document version"),
        (MAGIC + b"\x82\x00\x02", "overlong varint"),
    ],
)
def test_decoder_requires_a_canonical_prefix(document, start, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        ExtensionDocument.decode(start + document.encode()[len(PREFIX) :])


@pytest.mark.parametrize("part", ["header", "body"])
def test_lengths_have_one_encoding_and_stay_within_bounds(document, part) -> None:
    header, body = map(dumps_deterministic, document.to_cbor_sections())
    before = PREFIX if part == "header" else PREFIX + _section(header)
    section = header if part == "header" else body
    after = _section(body) if part == "header" else b""
    with pytest.raises(ValueError, match="overlong varint"):
        ExtensionDocument.decode(before + _overlong_uvarint(len(section)) + section + after)
    with pytest.raises(ValueError, match=f"extension {part} exceeds"):
        ExtensionDocument.decode(before + encode_uvarint(MAX_MANIFEST_CBOR_BYTES + 1))
    truncated = (
        "truncated extension header" if part == "header" else "extension body length mismatch"
    )
    with pytest.raises(ValueError, match=truncated):
        ExtensionDocument.decode(before + _section(section)[:-1])


@pytest.mark.parametrize("part", ["header", "body"])
def test_decode_rejects_indefinite_cbor(document, part) -> None:
    header, body = map(dumps_deterministic, document.to_cbor_sections())
    indefinite = b"\xbf\xff"
    data = (
        PREFIX
        + _section(indefinite if part == "header" else header)
        + _section(indefinite if part == "body" else body)
    )
    with pytest.raises(ValueError, match=f"extension {part} must use deterministic CBOR"):
        ExtensionDocument.decode(data)


def test_extension_codec_dispatch(document) -> None:
    (file,) = document.files
    document = replace(document, files=(replace(file, mtime=None),))
    encoded = encode_extension_document(document)
    assert encoded[:4] == b"AY\x02\x02"
    assert decode_extension_document(encoded) == document
    assert decode_document(encoded) == (2, document)

    with pytest.raises(ValueError, match="expected standalone backup document kind"):
        decode_backup_document(encoded)
    with pytest.raises(ValueError):
        decode_document(b"AY\x02\x01" + encoded[4:])
    with pytest.raises(ValueError, match="extension body length mismatch"):
        ExtensionDocument.decode(encoded + b"\x00")
