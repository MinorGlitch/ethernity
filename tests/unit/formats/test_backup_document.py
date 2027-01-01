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
import unicodedata
from dataclasses import replace
from unittest import mock

import cbor2
import pytest

from ethernity.core.bounds import (
    MAX_DECOMPRESSED_PAYLOAD_BYTES,
    MAX_MANIFEST_CBOR_BYTES,
    MAX_MANIFEST_FILES,
)
from ethernity.core.models import DocumentPlan
from ethernity.encoding.varint import encode_uvarint
from ethernity.formats.document_codec import (
    MAGIC,
    build_manifest_and_payload,
    decode_backup_document,
    decode_manifest,
    encode_backup_document,
    encode_manifest,
    extract_payloads,
)
from ethernity.formats.manifest import (
    MANIFEST_VERSION,
    PATH_ENCODING_DIRECT,
    PATH_ENCODING_PREFIX_TABLE,
    PAYLOAD_CODEC_GZIP,
    PAYLOAD_CODEC_RAW,
    BackupFile,
    BackupManifest,
    ManifestFile,
)
from ethernity.formats.payload_codec import (
    PAYLOAD_ENCODING_AUTO,
    PayloadEncodingMode,
    encode_payload_for_manifest,
)
from ethernity.jobs.shared.backup import _prepare_backup_document
from ethernity.jobs.shared.file_inputs import InputFile

TEST_SIGNING_SEED = b"\x11" * 32
UNSAFE_PATHS = (
    ("/abs/file.txt", "must be relative (no leading '/')"),
    (r"dir\file.txt", "must use POSIX separators ('/')"),
    ("dir/../file.txt", "must not contain '.' or '..' path segments"),
    ("dir//file.txt", "must not contain empty path segments"),
)


ENTRY = ManifestFile("payload.bin", 4, hashlib.sha256(b"data").digest(), None)
MANIFEST = BackupManifest(created_at=0.0, signing_seed=TEST_SIGNING_SEED, files=(ENTRY,))
DIRECTORY = replace(MANIFEST, signing_seed=None, input_origin="directory", input_roots=("payload",))


def _entry(path="payload.bin", *, size=4, hash_value=b"\x00" * 32, mtime=None, prefix_index=None):
    fields = [path, size, hash_value, mtime]
    return fields if prefix_index is None else [prefix_index, *fields]


def _manifest(**changes):
    """Build raw legacy fields without running the encoder's validation."""
    prefix = 0 if changes.get("path_encoding") == PATH_ENCODING_PREFIX_TABLE else None
    return {
        "version": MANIFEST_VERSION,
        "created": 0.0,
        "sealed": False,
        "seed": TEST_SIGNING_SEED,
        "input_origin": "file",
        "input_roots": [],
        "path_encoding": PATH_ENCODING_DIRECT,
        "path_prefixes": [""],
        "payload_codec": PAYLOAD_CODEC_RAW,
        "files": [_entry(prefix_index=prefix)],
        **changes,
    }


def _manifest_without(key, *, path_encoding=PATH_ENCODING_DIRECT):
    data = _manifest(path_encoding=path_encoding)
    del data[key]
    return data


def _legacy_document(manifest: dict, payload: bytes = b"") -> bytes:
    raw = cbor2.dumps(manifest, canonical=True)
    return MAGIC + b"\x01" + encode_uvarint(len(raw)) + raw + encode_uvarint(len(payload)) + payload


def test_root_builder_rejects_file_ancestor_paths(subtests) -> None:
    for paths in (("a", "a/b"), ("a/b", "a"), ("caf\u00e9", "cafe\u0301/file")):
        with subtests.test(paths=paths):
            with pytest.raises(ValueError, match="ancestor of file"):
                build_manifest_and_payload(
                    [BackupFile(path=path, data=b"x", mtime=None) for path in paths],
                    sealed=True,
                    created_at=0.0,
                )


def test_root_encoder_rejects_file_ancestor_paths() -> None:
    files = tuple(replace(ENTRY, path=path) for path in ("a", "a/b"))
    with pytest.raises(ValueError, match="ancestor of file"):
        encode_manifest(replace(DIRECTORY, files=files))


def test_root_decoder_rejects_file_ancestors_in_both_path_encodings(subtests) -> None:
    for encoding in (PATH_ENCODING_DIRECT, PATH_ENCODING_PREFIX_TABLE):
        with subtests.test(encoding=encoding):
            files = (
                [_entry(path=path) for path in ("a", "a/b")]
                if encoding == PATH_ENCODING_DIRECT
                else [
                    _entry(prefix_index=0, path="a"),
                    _entry(prefix_index=1, path="b"),
                ]
            )
            data = _manifest(
                path_encoding=encoding,
                path_prefixes=["", "a"],
                files=files,
            )
            with pytest.raises(ValueError, match="ancestor of file"):
                decode_manifest(cbor2.dumps(data, canonical=True), document_version=1)


def test_legacy_decoder_rejects_invalid_fields(subtests) -> None:
    prefix_table = PATH_ENCODING_PREFIX_TABLE
    origins = "manifest input_origin must be one of: file, directory, mixed"
    encodings = "manifest path_encoding must be one of: direct, prefix_table"
    map_entry = {"path": "payload.bin", "size": 4, "hash": b"\x00" * 32, "mtime": None}
    hex_hash = _entry(hash_value="00" * 32)
    second_prefix = _entry(prefix_index=1, path="payload.bin")
    for name, data, message in (
        ("version 2", _manifest(version=2), "unsupported manifest version: 2"),
        ("version 4", _manifest(version=4), "unsupported manifest version: 4"),
        (
            "bool created",
            _manifest(created=True),
            "manifest created must be a number",
        ),
        ("text seed", _manifest(seed="not-bytes"), "manifest seed must be bytes"),
        (
            "unsealed without seed",
            _manifest(seed=None),
            "manifest seed must be bytes",
        ),
        (
            "sealed with seed",
            _manifest(sealed=True, seed=TEST_SIGNING_SEED),
            "manifest seed must be null for sealed manifests",
        ),
        ("no origin", _manifest_without("input_origin"), "manifest input_origin is required"),
        ("unknown origin", _manifest(input_origin="archive"), origins),
        ("no roots", _manifest_without("input_roots"), "manifest input_roots is required"),
        (
            "roots are no list",
            _manifest(input_roots="root"),
            "manifest input_roots must be a list",
        ),
        (
            "file with roots",
            _manifest(input_origin="file", input_roots=["vault"]),
            "manifest input_roots must be empty when input_origin is file",
        ),
        ("no codec", _manifest_without("payload_codec"), "manifest payload_codec is required"),
        (
            "no encoding",
            _manifest_without("path_encoding"),
            "manifest path_encoding is required",
        ),
        ("unknown encoding", _manifest(path_encoding="legacy"), encodings),
        (
            "no prefixes",
            _manifest_without("path_prefixes", path_encoding=prefix_table),
            "manifest path_prefixes is required for prefix_table encoding",
        ),
        (
            "prefixes are no list",
            _manifest(path_encoding=prefix_table, path_prefixes="not-a-list"),
            "manifest path_prefixes must be a list or tuple",
        ),
        (
            "prefix with an empty segment",
            _manifest(
                path_encoding=prefix_table,
                path_prefixes=["", "dir//name"],
                files=[second_prefix],
            ),
            "manifest path_prefix must not contain empty path segments",
        ),
        (
            "prefix that is not in the table",
            _manifest(path_encoding=prefix_table, path_prefixes=[""], files=[second_prefix]),
            "manifest file prefix_index out of range",
        ),
        (
            "file as a map",
            _manifest(path_encoding=PATH_ENCODING_DIRECT, files=[map_entry]),
            "manifest file entry must use array encoding",
        ),
        (
            "direct file with a fifth value",
            _manifest(files=[["payload.bin", 4, b"\x00" * 32, None, "extra"]]),
            "manifest file entry must contain exactly 4 items",
        ),
        (
            "prefix file with a sixth value",
            _manifest(
                path_encoding=prefix_table,
                path_prefixes=[""],
                files=[[0, "payload.bin", 4, b"\x00" * 32, None, "extra"]],
            ),
            "manifest file entry must contain exactly 5 items",
        ),
        (
            "hash as hex",
            _manifest(files=[hex_hash]),
            "manifest file hash must be 32 raw bytes",
        ),
    ):
        with subtests.test(name):
            with pytest.raises(ValueError) as caught:
                BackupManifest.from_cbor(data, document_version=1)
            assert str(caught.value) == message


def test_encode_manifest_rejects_empty_files() -> None:
    with pytest.raises(ValueError, match="files"):
        encode_manifest(replace(DIRECTORY, files=()))


def test_build_manifest_defaults_created_at_to_integer_seconds() -> None:
    parts = [BackupFile(path="payload.bin", data=b"data", mtime=1)]
    with mock.patch("ethernity.formats.document_codec.time.time", return_value=1234.75):
        manifest, _payload = build_manifest_and_payload(parts, sealed=True)

    assert manifest.created_at == 1234.0


@mock.patch("ethernity.formats.manifest.dumps_deterministic")
def test_manifest_encoding_tie_breaker_prefers_direct(dumps_deterministic: mock.MagicMock) -> None:
    dumps_deterministic.side_effect = [b"ab", b"cd"]

    manifest = replace(MANIFEST, files=(replace(ENTRY, path="docs/file.txt"),))
    assert manifest.to_cbor()["path_encoding"] == PATH_ENCODING_DIRECT


def test_deterministic_manifest_and_document_roundtrip() -> None:
    payload = b"hello world"
    entry = ManifestFile(
        path="payload.bin",
        size=len(payload),
        sha256=bytes.fromhex("b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9"),
        mtime=None,
    )
    manifest = BackupManifest(created_at=1234.0, signing_seed=TEST_SIGNING_SEED, files=(entry,))
    first = encode_manifest(manifest)
    assert encode_manifest(manifest) == first
    encoded = encode_backup_document(payload, manifest)
    decoded, data = decode_backup_document(encoded)
    assert decoded == manifest
    assert data == payload
    assert extract_payloads(decoded, data) == [(entry, payload)]


def test_backup_requires_magic_and_complete_payload() -> None:
    encoded = encode_backup_document(b"data", MANIFEST)
    with pytest.raises(ValueError):
        decode_backup_document(b"ZZ" + encoded[len(MAGIC) :])
    with pytest.raises(ValueError):
        decode_backup_document(encoded[:-1])


def test_extraction_checks_both_size_and_content() -> None:
    with pytest.raises(ValueError):
        extract_payloads(MANIFEST, b"date")
    with pytest.raises(ValueError, match="does not match manifest sizes"):
        extract_payloads(MANIFEST, b"dat")
    with pytest.raises(ValueError, match="length"):
        extract_payloads(MANIFEST, b"data with a suffix")


def test_sorted_paths_retain_their_data_and_times_in_a_sealed_backup() -> None:
    parts = [
        BackupFile("dir/beta.txt", b"beta", None),
        BackupFile("dir/alpha.txt", b"alpha", 1704067200),
    ]
    manifest, payload = build_manifest_and_payload(parts, sealed=True, created_at=10.0)
    assert payload == b"alphabeta"
    assert manifest.sealed
    assert [(file.path, file.mtime) for file in manifest.files] == [
        ("dir/alpha.txt", 1704067200),
        ("dir/beta.txt", None),
    ]
    assert decode_backup_document(encode_backup_document(payload, manifest)) == (manifest, payload)


@pytest.mark.parametrize(
    "data", [b"X", bytes(range(256)), b"X" * 1024**2], ids=["byte", "binary", "large"]
)
def test_unsealed_payload_and_signing_seed_roundtrip(data) -> None:
    manifest, payload = build_manifest_and_payload(
        [BackupFile("docs/file.txt", data, None)],
        sealed=False,
        created_at=1.0,
        signing_seed=TEST_SIGNING_SEED,
    )
    assert payload == data
    restored, files = decode_backup_document(encode_backup_document(payload, manifest))
    assert restored.signing_seed == TEST_SIGNING_SEED
    assert restored.files[0].path == "docs/file.txt"
    assert restored.files[0].mtime is None
    assert files == data


def test_manifest_prefix_table_manual_roundtrip() -> None:
    data = _manifest(
        sealed=True,
        seed=None,
        path_encoding=PATH_ENCODING_PREFIX_TABLE,
        path_prefixes=["", "dir"],
        files=[
            _entry(prefix_index=1, path="alpha.txt", mtime=1),
            _entry(prefix_index=1, path="beta.txt", mtime=2),
        ],
    )
    manifest = BackupManifest.from_cbor(data, document_version=1)
    assert [entry.path for entry in manifest.files] == ["dir/alpha.txt", "dir/beta.txt"]


def test_manifest_normalizes_paths_to_nfc() -> None:
    composed = "caf\u00e9.txt"
    decomposed = "cafe\u0301.txt"
    assert composed != decomposed
    assert unicodedata.normalize("NFC", decomposed) == composed

    parts = [BackupFile(path=decomposed, data=b"x", mtime=None)]
    manifest, payload = build_manifest_and_payload(
        parts,
        sealed=True,
        created_at=0.0,
    )
    assert manifest.files[0].path == composed

    encoded = encode_backup_document(payload, manifest)
    decoded_manifest, _ = decode_backup_document(encoded)
    assert decoded_manifest.files[0].path == composed


def test_manifest_duplicate_paths_after_normalization_raise() -> None:
    composed = "caf\u00e9.txt"
    decomposed = "cafe\u0301.txt"
    parts = [
        BackupFile(path=composed, data=b"a", mtime=None),
        BackupFile(path=decomposed, data=b"b", mtime=None),
    ]
    with pytest.raises(ValueError):
        build_manifest_and_payload(parts, sealed=True, created_at=0.0)


def test_manifest_rejects_invalid_utf8_paths() -> None:
    parts = [BackupFile(path="bad\udcff.txt", data=b"x", mtime=None)]
    with pytest.raises(ValueError):
        build_manifest_and_payload(parts, sealed=True, created_at=0.0)


def test_manifest_builder_rejects_unsafe_paths(subtests) -> None:
    for path, reason in UNSAFE_PATHS:
        with subtests.test(path=path):
            with pytest.raises(ValueError) as caught:
                build_manifest_and_payload(
                    [BackupFile(path=path, data=b"x", mtime=None)], sealed=True, created_at=0.0
                )
            assert str(caught.value) == f"payload path {reason}"


def test_manifest_decoder_rejects_unsafe_paths(subtests) -> None:
    for path, reason in UNSAFE_PATHS:
        with subtests.test(path=path):
            data = _manifest(sealed=True, seed=None, files=[_entry(path=path)])
            with pytest.raises(ValueError) as caught:
                BackupManifest.from_cbor(data, document_version=1)
            assert str(caught.value) == f"manifest file path {reason}"


def test_manifest_decoder_normalizes_paths_to_nfc() -> None:
    composed = "caf\u00e9.txt"
    decomposed = "cafe\u0301.txt"
    data = _manifest(
        sealed=True,
        seed=None,
        files=[_entry(path=decomposed)],
    )
    manifest = BackupManifest.from_cbor(data, document_version=1)
    assert manifest.files[0].path == composed


def test_manifest_decoder_rejects_duplicate_paths_after_normalization() -> None:
    composed = "caf\u00e9.txt"
    decomposed = "cafe\u0301.txt"
    data = _manifest(
        sealed=True,
        seed=None,
        files=[
            _entry(path=composed),
            _entry(path=decomposed),
        ],
    )
    with pytest.raises(ValueError):
        BackupManifest.from_cbor(data, document_version=1)


def test_encode_manifest_rejects_bool_created_timestamp() -> None:
    with pytest.raises(ValueError, match="created"):
        encode_manifest(replace(DIRECTORY, created_at=True))


def test_non_finite_creation_time_is_rejected_by_both_codecs(subtests) -> None:
    for timestamp in (float("nan"), float("inf"), float("-inf")):
        with subtests.test(timestamp=timestamp):
            data = _manifest(created=timestamp)
            with pytest.raises(ValueError, match="finite"):
                BackupManifest.from_cbor(data, document_version=1)
            with pytest.raises(ValueError, match="finite"):
                encode_manifest(replace(DIRECTORY, created_at=timestamp))


def test_manifest_rejects_zero_raw_len_for_empty_gzip_payload() -> None:
    empty = replace(ENTRY, size=0, sha256=hashlib.sha256(b"").digest())
    with pytest.raises(ValueError, match="gzip payload size"):
        encode_manifest(replace(DIRECTORY, files=(empty,), payload_codec=PAYLOAD_CODEC_GZIP))


def test_encode_manifest_rejects_invalid_file_entry_fields(subtests) -> None:
    valid = ManifestFile(path="payload.bin", size=1, sha256=b"\x00" * 32, mtime=1)
    encode_manifest(BackupManifest(created_at=0.0, signing_seed=None, files=(valid,)))
    for file, message in (
        (replace(valid, size=True), "manifest file size must be a non-negative int"),
        (replace(valid, sha256=b"\x00" * 31), "manifest file hash must be 32 raw bytes"),
        (replace(valid, mtime=True), "manifest file mtime must be an int"),
    ):
        with subtests.test(message=message):
            manifest = BackupManifest(created_at=0.0, signing_seed=None, files=(file,))
            with pytest.raises(ValueError, match=message):
                encode_manifest(manifest)


def test_manifest_rejects_invalid_input_root_label(subtests) -> None:
    for root in ("dir/name", "a\\b", ".", "..", "C:notes", "/abs", "bad\x01"):
        with subtests.test(root=root):
            data = _manifest(input_origin="directory", input_roots=[root])
            with pytest.raises(ValueError, match="input_root"):
                BackupManifest.from_cbor(data, document_version=1)


@pytest.mark.parametrize("origin", ["directory", "mixed"])
def test_input_roots_are_required_and_retain_whitespace(origin) -> None:
    data = _manifest(input_origin=origin, input_roots=["vault", " vault "])
    manifest = BackupManifest.from_cbor(data, document_version=1)
    assert manifest.input_origin == origin
    assert manifest.input_roots == ("vault", " vault ")
    with pytest.raises(ValueError, match="input_roots"):
        BackupManifest.from_cbor({**data, "input_roots": []}, document_version=1)


def test_manifest_ignores_unknown_keys() -> None:
    data = _manifest()
    data["extra"] = 123
    manifest = BackupManifest.from_cbor(data, document_version=1)
    assert manifest.signing_seed == TEST_SIGNING_SEED


def test_manifest_decoder_rejects_nondeterministic_cbor() -> None:
    data = _manifest()
    nondeterministic = cbor2.dumps(data, canonical=False)
    deterministic = cbor2.dumps(data, canonical=True)
    assert nondeterministic != deterministic
    with pytest.raises(ValueError, match="deterministic CBOR"):
        decode_manifest(nondeterministic)


def test_manifest_size_limit_is_inclusive(monkeypatch) -> None:
    manifest = replace(MANIFEST, signing_seed=None)
    encoded = encode_manifest(manifest)
    assert len(encoded) <= MAX_MANIFEST_CBOR_BYTES
    limit = "ethernity.formats.document_codec.MAX_MANIFEST_CBOR_BYTES"
    monkeypatch.setattr(limit, len(encoded))
    assert encode_manifest(manifest) == encoded
    monkeypatch.setattr(limit, len(encoded) - 1)
    with pytest.raises(ValueError, match="MAX_MANIFEST_CBOR_BYTES"):
        encode_manifest(manifest)


def test_decode_manifest_rejects_manifest_cbor_bound_overflow() -> None:
    oversize_bytes = b"\x00" * (MAX_MANIFEST_CBOR_BYTES + 1)
    with pytest.raises(ValueError, match="MAX_MANIFEST_CBOR_BYTES"):
        decode_manifest(oversize_bytes)


def test_manifest_file_limit_is_inclusive() -> None:
    files = tuple(replace(ENTRY, path=f"f{i}.txt") for i in range(MAX_MANIFEST_FILES))
    manifest = BackupManifest(created_at=0.0, signing_seed=None, files=files)
    assert len(decode_manifest(encode_manifest(manifest)).files) == MAX_MANIFEST_FILES
    with pytest.raises(ValueError, match="MAX_MANIFEST_FILES"):
        encode_manifest(replace(manifest, files=(*files, ENTRY)))


def test_many_files_manifest() -> None:
    parts = [
        BackupFile(path=f"file_{i:03d}.txt", data=f"content {i}".encode(), mtime=i)
        for i in range(100)
    ]
    manifest, payload = build_manifest_and_payload(
        parts, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
    )
    assert len(manifest.files) == 100
    encoded = encode_backup_document(payload, manifest)
    assert decode_backup_document(encoded) == (manifest, payload)


def test_backup_requires_input_files() -> None:
    with pytest.raises(ValueError, match="at least one"):
        build_manifest_and_payload([], sealed=False, created_at=0.0)
    with pytest.raises(ValueError, match="files"):
        decode_backup_document(_legacy_document(_manifest(sealed=True, seed=None, files=[])))


def test_duplicate_paths_raise() -> None:
    parts = [BackupFile("same.txt", b"first", None), BackupFile("same.txt", b"second", None)]
    with pytest.raises(ValueError, match="duplicate"):
        build_manifest_and_payload(
            parts, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
        )


def test_legacy_document_requires_a_canonical_version() -> None:
    encoded = _legacy_document(_manifest(sealed=True, seed=None), b"data")
    with pytest.raises(ValueError, match="short"):
        decode_backup_document(b"A")
    with pytest.raises(ValueError, match="version"):
        decode_backup_document(MAGIC + encode_uvarint(99) + encoded[3:])
    with pytest.raises(ValueError, match="overlong varint"):
        decode_backup_document(MAGIC + b"\x81\x00" + encoded[3:])


@pytest.mark.parametrize(
    "codec, raw_len, size, reason",
    [
        (PAYLOAD_CODEC_RAW, 1, 1, "payload_raw_len"),
        (PAYLOAD_CODEC_GZIP, None, 1, "payload_raw_len"),
        (PAYLOAD_CODEC_GZIP, 999, 1, "must match sum"),
        (
            PAYLOAD_CODEC_GZIP,
            MAX_DECOMPRESSED_PAYLOAD_BYTES + 1,
            MAX_DECOMPRESSED_PAYLOAD_BYTES + 1,
            "MAX_DECOMPRESSED_PAYLOAD_BYTES",
        ),
    ],
)
def test_manifest_checks_raw_payload_size(codec, raw_len, size, reason) -> None:
    data = _manifest(sealed=True, seed=None, payload_codec=codec, files=[_entry(size=size)])
    if raw_len is not None:
        data["payload_raw_len"] = raw_len
    with pytest.raises(ValueError, match=reason):
        decode_manifest(cbor2.dumps(data, canonical=True), document_version=1)


def test_gzip_extraction_requires_one_complete_stream_of_the_declared_size() -> None:
    data = b"payload" * 40
    compressed = gzip.compress(data, mtime=0)
    entry = replace(ENTRY, size=len(data), sha256=hashlib.sha256(data).digest())
    manifest = replace(MANIFEST, payload_codec=PAYLOAD_CODEC_GZIP, files=(entry,))
    assert extract_payloads(manifest, compressed) == [(entry, data)]
    for size in (len(data) - 1, len(data) + 1):
        with pytest.raises(ValueError, match="payload_raw_len"):
            extract_payloads(replace(manifest, files=(replace(entry, size=size),)), compressed)
    oversized = replace(entry, size=MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)
    with pytest.raises(ValueError, match="MAX_DECOMPRESSED_PAYLOAD_BYTES"):
        extract_payloads(replace(manifest, files=(oversized,)), compressed)
    with pytest.raises(ValueError, match="trailing data"):
        extract_payloads(manifest, compressed + b"junk")
    with pytest.raises(ValueError, match="invalid gzip payload"):
        extract_payloads(manifest, compressed[:-1])


def _prepare(
    *files: InputFile,
    sealed: bool = False,
    origin: str = "file",
    roots: tuple[str, ...] = (),
    codec: PayloadEncodingMode = PAYLOAD_ENCODING_AUTO,
) -> tuple[BackupManifest, bytes]:
    document, _ = _prepare_backup_document(
        list(files),
        DocumentPlan(sealed=sealed),
        TEST_SIGNING_SEED,
        origin,
        list(roots),
        payload_codec_mode=codec,
    )
    return decode_backup_document(document)


def test_a_sealed_backup_has_no_signing_seed() -> None:
    manifest, _ = _prepare(InputFile(None, "sealed.txt", b"sealed content", None), sealed=True)

    assert manifest.sealed
    assert manifest.signing_seed is None


def test_an_unsealed_backup_has_its_files_in_order_and_the_signing_seed() -> None:
    manifest, payload = _prepare(
        InputFile(None, "file1.txt", b"content1", 100),
        InputFile(None, "dir/file2.txt", b"content2", 200),
        InputFile(None, "file3.bin", b"content3", 300),
        origin="mixed",
        roots=("input",),
    )

    assert [file.path for file in manifest.files] == ["dir/file2.txt", "file1.txt", "file3.bin"]
    assert payload == b"content2content1content3"
    assert manifest.signing_seed == TEST_SIGNING_SEED


@pytest.mark.parametrize(
    "mode,data,expected",
    [
        pytest.param("auto", b"A" * 4096, "gzip", id="auto-smaller"),
        pytest.param("auto", bytes(range(256)), "raw", id="auto-larger"),
        pytest.param("raw", b"A" * 4096, "raw", id="force-raw"),
        pytest.param("gzip", bytes(range(256)), "gzip", id="force-gzip"),
    ],
)
def test_backup_stores_and_extracts_the_selected_encoding(mode, data, expected) -> None:
    manifest, payload = _prepare(InputFile(None, "data.bin", data, None), codec=mode)

    assert manifest.payload_codec == expected
    if expected == "raw":
        assert payload == data
        assert manifest.payload_raw_len is None
    else:
        assert gzip.decompress(payload) == data
        assert manifest.payload_raw_len == len(data)
        if mode == "auto":
            assert len(payload) < len(data)
    assert extract_payloads(manifest, payload)[0][1] == data


def test_encoder_rejects_unknown_modes_and_oversized_input(monkeypatch) -> None:
    with pytest.raises(ValueError, match="unsupported payload encoding mode"):
        encode_payload_for_manifest(b"payload", mode="brotli")
    monkeypatch.setattr("ethernity.formats.payload_codec.MAX_DECOMPRESSED_PAYLOAD_BYTES", 8)
    with pytest.raises(ValueError, match="MAX_DECOMPRESSED_PAYLOAD_BYTES"):
        encode_payload_for_manifest(b"A" * 9)
