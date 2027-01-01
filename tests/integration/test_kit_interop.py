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

import base64
import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from ethernity.crypto import encrypt_bytes_with_passphrase
from ethernity.crypto.document_identity import doc_hash_from_ciphertext
from ethernity.crypto.signing import derive_public_key, sign_auth
from ethernity.extensions.build import _build_extension_document
from ethernity.extensions.chain import extract_root_files
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    encode_backup_document,
    encode_extension_document,
)
from ethernity.formats.extension_chunking import default_extension_chunker
from ethernity.formats.extension_document import ExtensionChunkingProfile
from ethernity.formats.manifest import BackupFile
from tests import PROJECT_ROOT, TEST_ROOT
from tests.support.commands import cli_subprocess_timeout_seconds

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node runtime is required")


def _run_kit(script: str, source: Path) -> str:
    result = subprocess.run(
        ["node", PROJECT_ROOT / "kit" / "scripts" / script, source],
        cwd=PROJECT_ROOT,
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=cli_subprocess_timeout_seconds(),
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout


def test_kit_parse_vectors() -> None:
    vectors = TEST_ROOT / "fixtures" / "recovery_parse_vectors.json"
    assert "parse vectors passed" in _run_kit("run_parse_vectors.mjs", vectors)


def _files(result: dict) -> dict[str, bytes]:
    files = result["files"]
    decoded = {item["path"]: base64.b64decode(item["data_base64"]) for item in files}
    assert len(decoded) == len(files), "Duplicate paths in the recovered files"
    return decoded


@pytest.mark.parametrize(
    "encoding, origin, roots, inputs",
    [
        # A leading BOM is part of the filename and must survive UTF-8 decoding.
        (
            "direct",
            "file",
            (),
            (
                BackupFile(path="\ufeffnotes.txt", data=b"\x01\x02\x03", mtime=1700000000),
                BackupFile(path="plain.txt", data=b"hello", mtime=None),
            ),
        ),
        (
            "prefix_table",
            "directory",
            ("vault",),
            tuple(
                BackupFile(
                    path=f"vault/customer_{idx:02d}/record_{idx:02d}.txt",
                    data=f"entry-{idx}".encode(),
                    mtime=1700000000 + idx,
                )
                for idx in range(10)
            ),
        ),
    ],
    ids=["direct-leading-bom", "prefix-table"],
)
def test_kit_extracts_python_backup(tmp_path, encoding, origin, roots, inputs):
    manifest, payload = build_manifest_and_payload(
        inputs, sealed=True, input_origin=origin, input_roots=roots
    )
    assert manifest.to_cbor()["path_encoding"] == encoding
    path = tmp_path / "backup.bin"
    path.write_bytes(encode_backup_document(payload, manifest))
    result = json.loads(_run_kit("run_extract_backup.mjs", path))
    assert _files(result) == {part.path: part.data for part in inputs}


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _document(ciphertext: bytes, seed: bytes) -> dict:
    public = derive_public_key(seed)
    digest = doc_hash_from_ciphertext(ciphertext)
    return {
        "ciphertext": _base64(ciphertext),
        "doc_hash": _base64(digest),
        "auth": {
            "version": 1,
            "doc_hash": _base64(digest),
            "sign_pub": _base64(public),
            "signature": _base64(sign_auth(digest, sign_pub=public, sign_priv=seed)),
        },
    }


def test_python_extension_chain_recovers_in_kit(tmp_path: Path) -> None:
    passphrase = "kit interop passphrase"
    signing_seed = b"\x42" * 32
    root_input_files = (BackupFile(path="plain.txt", data=b"root value", mtime=1_700_000_000),)
    root_manifest, root_payload = build_manifest_and_payload(
        root_input_files,
        sealed=False,
        signing_seed=signing_seed,
        input_origin="directory",
        input_roots=("vault",),
    )
    root_plaintext = encode_backup_document(root_payload, root_manifest)
    root_ciphertext, _ = encrypt_bytes_with_passphrase(
        root_plaintext,
        passphrase=passphrase,
    )
    root_doc_hash = doc_hash_from_ciphertext(root_ciphertext)

    restored_root_files = extract_root_files(root_manifest, root_payload)
    chunking = ExtensionChunkingProfile(
        algorithm_id=1,
        target_size=16 * 1024,
        min_size=4 * 1024,
        max_size=64 * 1024,
    )
    existing_chunks: dict[bytes, bytes] = {}
    for item in restored_root_files:
        for start, end in default_extension_chunker(item.data, chunking):
            chunk = item.data[start:end]
            existing_chunks.setdefault(hashlib.sha256(chunk).digest(), chunk)
    extension = _build_extension_document(
        index=1,
        parent_doc_hash=root_doc_hash,
        root_doc_hash=root_doc_hash,
        chunking=chunking,
        input_files=(
            SimpleNamespace(relative_path="plain.txt", data=b"updated value", mtime=1),
            SimpleNamespace(relative_path="extra.txt", data=b"added value", mtime=2),
        ),
        existing_file_sizes={item.path: item.size for item in restored_root_files},
        existing_chunks=existing_chunks,
        existing_file_bytes=sum(item.size for item in restored_root_files),
    ).document
    extension_plaintext = encode_extension_document(extension)
    extension_ciphertext, _ = encrypt_bytes_with_passphrase(
        extension_plaintext,
        passphrase=passphrase,
    )

    source = tmp_path / "documents.json"
    request = {
        "passphrase": passphrase,
        "documents": [
            _document(root_ciphertext, signing_seed),
            _document(extension_ciphertext, signing_seed),
        ],
        "freshness_unknown_acknowledged": True,
    }
    source.write_text(json.dumps(request), encoding="utf-8")
    result = json.loads(_run_kit("run_recover_documents.mjs", source))
    assert result["selected_extension_index"] == 1
    assert (
        result["selected_extension_doc_hash"]
        == doc_hash_from_ciphertext(extension_ciphertext).hex()
    )
    assert result["freshness_scope"] == "supplied_carriers_only"
    assert result["freshness_decision"] == "supplied_pages_freshness_unknown"
    assert result["replay_target"] == "latest"
    assert result["manifest"]["input_origin"] == "directory"
    assert result["manifest"]["input_roots"] == ["reconstructed-state"]
    assert _files(result) == {"extra.txt": b"added value", "plain.txt": b"updated value"}
