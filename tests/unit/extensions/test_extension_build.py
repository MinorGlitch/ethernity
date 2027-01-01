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

import hashlib
from functools import partial

import pytest

from ethernity.core.bounds import MAX_DECOMPRESSED_PAYLOAD_BYTES, MAX_MANIFEST_FILES
from ethernity.extensions.build import _build_extension_document
from ethernity.formats.extension_chunking import default_extension_chunker
from ethernity.formats.extension_constants import (
    CHUNK_CODEC_GZIP,
    CHUNK_CODEC_RAW,
)
from ethernity.formats.extension_document import (
    ExtensionChunkingProfile,
)
from ethernity.jobs.shared.file_inputs import InputFile
from tests.support.backups import CHUNKING


def _chunk_map(data: bytes, profile: ExtensionChunkingProfile) -> dict[bytes, bytes]:
    return {
        hashlib.sha256(data[start:end]).digest(): data[start:end]
        for start, end in default_extension_chunker(data, profile)
    }


def _chunk_offsets_and_hashes(
    data: bytes,
    chunks: tuple[tuple[int, int], ...],
) -> tuple[list[int], list[str]]:
    data_view = memoryview(data)
    offsets = [end for _start, end in chunks]
    hashes = [hashlib.sha256(data_view[start:end]).hexdigest() for start, end in chunks]
    return offsets, hashes


_build = partial(
    _build_extension_document,
    index=2,
    parent_doc_hash=b"\x10" * 32,
    root_doc_hash=b"\x20" * 32,
    chunking=CHUNKING,
)


def test_builder_rejects_ancestor_conflicts_with_retained_paths(subtests) -> None:
    for existing_path, new_path in (
        ("a", "a/b"),
        ("a/b", "a"),
        ("caf\u00e9", "cafe\u0301/file"),
    ):
        with subtests.test(existing=existing_path, new=new_path):
            with pytest.raises(ValueError, match="ancestor of file"):
                _build(
                    index=1,
                    parent_doc_hash=b"\x20" * 32,
                    input_files=(InputFile(None, new_path, b"new", 1),),
                    existing_file_sizes={existing_path: 3},
                    existing_file_bytes=3,
                )


def test_default_extension_chunker_matches_algorithm_1_conformance_vectors(subtests) -> None:
    profile = CHUNKING
    vectors = (
        (b"", [], []),
        (
            bytes(range(256)) * 512,
            [65536, 131072],
            [
                "7daca2095d0438260fa849183dfc67faa459fdf4936e1bc91eec6b281b27e4c2",
                "7daca2095d0438260fa849183dfc67faa459fdf4936e1bc91eec6b281b27e4c2",
            ],
        ),
        (
            b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(4096)),
            [18096, 26931, 43917, 62046, 73496, 93396, 110690, 125496, 130017, 131072],
            [
                "2ee1e2166281185f001965a7c45631c880b8732f3f48a3f23d61805da105dda8",
                "eb1e03f0bac68f0171871be76601ab5e8ff1cd0b6ebe65fec952d4008d49d8ba",
                "715518ae12c7f500032a27dd79d7605f65e3b407ee2fe4b069f6deb8234ad476",
                "878633ff4a700041ebd6d4d852aed0215f6710cf6991d4f321a3b2fd2b2be830",
                "782c360b17d0e7cf76562843a8a199572c79e424f914ec72a79b35c2a5953480",
                "da2fa8816f90d81e80df05a7728bc46329dc0d77ea994cf91a21d4a4ae7d5fb1",
                "67b130801247f8d07cd21510e6bc3f37bb5b6a382b68ce9d622e464585647b38",
                "e8b033381f576d7d299a60c4fde4a718d3ebe2d15f6a914d2e5d5188108cc701",
                "eb32376d8f8546f442fac429456036034c22a9cee10c70fd39c3f575abe5696e",
                "dfd9fa02180e25f17871e98fd975ba8145952dc3e48f01b28ba4f1f8bee17df5",
            ],
        ),
        (
            ("alpha beta gamma delta\n" * 4096).encode("utf-8"),
            [65536, 94208],
            [
                "bfa07175ee95b43642ae3fbcad382d7ecf5dd7fad2d496933ad68e7f14f803af",
                "d4ffdf00862a1b920325b2fabc25e8621cbb7ce8171803702285b078fd0259c2",
            ],
        ),
    )

    for data, expected_offsets, expected_hashes in vectors:
        with subtests.test(size=len(data), chunks=len(expected_offsets)):
            chunks = default_extension_chunker(data, profile)
            offsets, hashes = _chunk_offsets_and_hashes(data, chunks)

            assert offsets == expected_offsets
            assert hashes == expected_hashes


def test_default_extension_chunker_reuses_chunks_after_small_prefix_insert() -> None:
    base = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(8000))
    built = _build(
        input_files=(InputFile(None, "updated.bin", b"prefix-" + base, 1),),
        existing_file_sizes={},
        existing_chunks=_chunk_map(base, CHUNKING),
    )
    assert built.stats.reused_chunks > 0
    assert built.stats.new_chunks > 0


def test_identical_files_share_one_chunk_and_sort_by_normalized_path() -> None:
    shared = b"shared bytes"
    built = _build(
        input_files=(
            InputFile(None, "o\u0308.txt", shared, 1),
            InputFile(None, "\u00f1.txt", shared, 2),
        ),
        existing_file_sizes={},
    )
    assert built.stats.changed_file_count == 2
    assert built.stats.file_bytes == len(shared) * 2
    assert built.stats.new_chunks == built.stats.reused_chunks == 1
    assert [item.path for item in built.document.files] == ["\u00f1.txt", "\u00f6.txt"]
    (chunk,) = built.document.chunks
    assert chunk.chunk_id == hashlib.sha256(shared).digest()
    assert [item.chunk_refs[0].chunk_id for item in built.document.files] == [chunk.chunk_id] * 2


def test_empty_file_needs_no_chunks() -> None:
    built = _build(
        index=1, input_files=(InputFile(None, "empty.txt", b"", None),), existing_file_sizes={}
    )
    (entry,) = built.document.files
    assert not entry.chunk_refs
    assert not built.document.chunks
    assert built.stats.new_chunks == built.stats.reused_chunks == 0


@pytest.mark.parametrize(
    ("data", "codec"),
    [
        pytest.param(b"A" * 8192, CHUNK_CODEC_GZIP, id="compressible"),
        pytest.param(
            b"".join(hashlib.sha256(f"noise-{i}".encode("ascii")).digest() for i in range(128)),
            CHUNK_CODEC_RAW,
            id="incompressible",
        ),
    ],
)
def test_builder_uses_gzip_only_if_smaller(data, codec) -> None:
    built = _build(
        index=1, input_files=(InputFile(None, "data.bin", data, 1),), existing_file_sizes={}
    )
    (chunk,) = built.document.chunks
    assert chunk.codec == codec
    chunks = {chunk.chunk_id: chunk.decode_data()}
    assert b"".join(chunks[ref.chunk_id] for ref in built.document.files[0].chunk_refs) == data
    if codec == CHUNK_CODEC_RAW:
        assert chunk.data == data


def test_builder_rejects_latest_state_size_overflow() -> None:
    size = MAX_DECOMPRESSED_PAYLOAD_BYTES - 4
    with pytest.raises(ValueError, match="latest file set exceeds MAX_DECOMPRESSED_PAYLOAD_BYTES"):
        _build(
            input_files=(InputFile(None, "grown.bin", b"b" * 8, 1),),
            existing_file_bytes=size,
            existing_file_sizes={"existing.bin": size},
        )


def test_builder_rejects_invalid_existing_sizes(subtests) -> None:
    for total, sizes, error in (
        (-1, {}, "existing file bytes must be a non-negative int"),
        (7, None, "existing file sizes are required"),
        (0, {"updated.bin": -1}, "existing file size must be a non-negative int"),
        (10, {"updated.bin": 2}, "existing file bytes must match existing file size total"),
    ):
        with subtests.test(total=total, sizes=sizes), pytest.raises(ValueError, match=error):
            _build(
                input_files=(InputFile(None, "updated.bin", b"updated", 1),),
                existing_file_bytes=total,
                existing_file_sizes=sizes,
            )


def test_shrinking_one_file_can_offset_growth_of_another(monkeypatch) -> None:
    monkeypatch.setattr("ethernity.extensions.build.MAX_DECOMPRESSED_PAYLOAD_BYTES", 25)
    built = _build(
        input_files=(
            InputFile(None, "a.bin", b"a" * 20, 1),
            InputFile(None, "z.bin", b"z" * 5, 1),
        ),
        existing_file_bytes=25,
        existing_file_sizes={"a.bin": 5, "z.bin": 20},
    )
    assert [item.path for item in built.document.files] == ["a.bin", "z.bin"]


@pytest.mark.parametrize("size", [0, 1])
def test_file_count_limit_includes_empty_files(size) -> None:
    message = (
        rf"latest file set exceeds MAX_MANIFEST_FILES \({MAX_MANIFEST_FILES}\): "
        f"{MAX_MANIFEST_FILES + 1} entries"
    )
    with pytest.raises(ValueError, match=message):
        _build(
            input_files=(InputFile(None, "new-file.txt", b"new", 1),),
            existing_file_bytes=MAX_MANIFEST_FILES * size,
            existing_file_sizes={f"existing-{i:04d}.txt": size for i in range(MAX_MANIFEST_FILES)},
        )


def test_builder_allows_replacement_at_file_count_limit() -> None:
    built = _build(
        input_files=(InputFile(None, "existing-0042.txt", b"replacement", 1),),
        existing_file_bytes=MAX_MANIFEST_FILES,
        existing_file_sizes={f"existing-{i:04d}.txt": 1 for i in range(MAX_MANIFEST_FILES)},
    )
    assert [item.path for item in built.document.files] == ["existing-0042.txt"]
