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
import tempfile
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
import segno

from ethernity.config.install import DEFAULT_CONFIG_PATH
from ethernity.crypto import encrypt_bytes_with_passphrase, generate_passphrase
from ethernity.crypto.sharding import encode_shard_payload, split_passphrase
from ethernity.crypto.signing import (
    derive_public_key,
    encode_auth_payload,
    sign_auth,
)
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    build_single_file_manifest,
    encode_backup_document,
)
from ethernity.formats.manifest import PAYLOAD_CODEC_GZIP, BackupFile
from ethernity.formats.payload_codec import encode_payload_for_manifest
from ethernity.render.fallback_text import format_zbase32_lines
from ethernity.tasks.restore import RestoreTaskState
from ethernity.workflows.recovery.service import (
    execute_recover_plan,
    inspect_restore_inventory,
    prepare_recover_plan,
)
from ethernity.workflows.shared.requests import RecoveryRequest
from tests.support.commands import suppress_output
from tests.support.quick_age import encrypt_quickly

TEST_SIGNING_SEED = b"\x11" * 32


def _qr_payload_text(frame: Frame) -> str:
    payload = encode_qr_payload(encode_frame(frame))
    if isinstance(payload, bytes):
        return payload.decode("ascii")
    return payload


@dataclass(frozen=True)
class _EncryptedBackup:
    ciphertext: bytes
    passphrase: str

    @property
    def doc_hash(self) -> bytes:
        return hashlib.blake2b(self.ciphertext, digest_size=32).digest()

    @property
    def doc_id(self) -> bytes:
        return self.doc_hash[:DOC_ID_LEN]

    def pages(self, *, chunk_size: int) -> list[Frame]:
        return chunk_payload(
            self.ciphertext,
            doc_id=self.doc_id,
            frame_type=FrameType.MAIN_DOCUMENT,
            chunk_size=chunk_size,
        )

    def page(self) -> Frame:
        """All of the backup in one frame."""

        (page,) = self.pages(chunk_size=len(self.ciphertext))
        return page

    def signature(self) -> Frame:
        sign_pub = derive_public_key(TEST_SIGNING_SEED)
        signature = sign_auth(self.doc_hash, sign_pub=sign_pub, sign_priv=TEST_SIGNING_SEED)
        return self._single(
            FrameType.AUTH,
            encode_auth_payload(self.doc_hash, sign_pub=sign_pub, signature=signature),
        )

    def shards(self) -> list[Frame]:
        """The frames of three shards, of which 2 open the backup."""

        shares = split_passphrase(
            self.passphrase,
            threshold=2,
            shares=3,
            doc_hash=self.doc_hash,
            sign_priv=TEST_SIGNING_SEED,
            sign_pub=derive_public_key(TEST_SIGNING_SEED),
        )
        return [
            self._single(FrameType.KEY_DOCUMENT, encode_shard_payload(share)) for share in shares
        ]

    def _single(self, frame_type: FrameType, data: bytes) -> Frame:
        return Frame(VERSION, frame_type, self.doc_id, index=0, total=1, data=data)


def _encrypt_with_new_passphrase(document: bytes) -> _EncryptedBackup:
    """Generate the passphrase as a backup does, but make a key that is quick to compute.

    ``test_recover_from_payloads_file`` uses the encryption of the product.
    """
    passphrase = generate_passphrase()
    return _EncryptedBackup(encrypt_quickly(document, passphrase), passphrase)


def _single_file_document(payload: bytes, name: str = "payload.bin") -> bytes:
    manifest = build_single_file_manifest(name, payload, signing_seed=TEST_SIGNING_SEED)
    return encode_backup_document(payload, manifest)


def _write_codes(path: Path, frames: Sequence[Frame]) -> str:
    path.write_text("\n".join(_qr_payload_text(frame) for frame in frames), encoding="utf-8")
    return str(path)


def _write_text(path: Path, frame: Frame) -> str:
    lines = format_zbase32_lines(
        encode_zbase32(encode_frame(frame)), group_size=4, line_length=80, line_count=None
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)


def _recover(output_path: Path, **inputs: Any) -> None:
    request = RecoveryRequest(
        output_path=str(output_path), config_path=str(DEFAULT_CONFIG_PATH), **inputs
    )
    with suppress_output():
        execute_recover_plan(prepare_recover_plan(request))


class TestIntegrationRecover(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output_path = self.folder / "out.bin"

    def test_recover_from_payloads_file(self) -> None:
        payload = b"hello integration"
        backup = _EncryptedBackup(
            *encrypt_bytes_with_passphrase(_single_file_document(payload), passphrase=None)
        )
        codes = _write_codes(self.folder / "frames.txt", backup.pages(chunk_size=8))

        _recover(
            self.output_path,
            payloads_file=codes,
            passphrase=backup.passphrase,
            allow_unsigned=True,
        )

        self.assertEqual(self.output_path.read_bytes(), payload)

    def test_recover_from_scan_image(self) -> None:
        payload = b"scan integration"
        backup = _encrypt_with_new_passphrase(_single_file_document(payload))
        picture = self.folder / "qr.png"
        code = segno.make(_qr_payload_text(backup.page()), error="Q")
        code.save(str(picture), kind="png", scale=4, border=2)

        _recover(
            self.output_path,
            scan_paths=[str(picture)],
            passphrase=backup.passphrase,
            allow_unsigned=True,
        )

        self.assertEqual(self.output_path.read_bytes(), payload)

    def test_recover_multi_file_output_dir(self) -> None:
        parts = [
            BackupFile(path="alpha.txt", data=b"alpha", mtime=1),
            BackupFile(path="beta/beta.txt", data=b"beta", mtime=2),
        ]
        manifest, payload = build_manifest_and_payload(
            parts, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
        )
        output_dir = self.folder / "out"
        backup = _encrypt_with_new_passphrase(encode_backup_document(payload, manifest))

        _recover(
            output_dir,
            recovery_text_file=_write_text(self.folder / "fallback.txt", backup.page()),
            passphrase=backup.passphrase,
            allow_unsigned=True,
        )

        self.assertEqual((output_dir / "alpha.txt").read_bytes(), b"alpha")
        self.assertEqual((output_dir / "beta" / "beta.txt").read_bytes(), b"beta")

    def test_recover_rejects_gzip_payload_with_trailing_bytes(self) -> None:
        raw_payload = b"gzip trailing integration" * 32
        parts = [BackupFile(path="payload.bin", data=raw_payload, mtime=None)]
        manifest, payload = build_manifest_and_payload(
            parts, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
        )
        encoded_payload, payload_codec = encode_payload_for_manifest(
            payload, mode=PAYLOAD_CODEC_GZIP
        )
        manifest = replace(manifest, payload_codec=payload_codec)
        backup = _encrypt_with_new_passphrase(
            encode_backup_document(encoded_payload + b"junk", manifest)
        )
        codes = _write_codes(self.folder / "frames.txt", backup.pages(chunk_size=64))

        with self.assertRaisesRegex(ValueError, "trailing data"):
            _recover(
                self.output_path,
                payloads_file=codes,
                passphrase=backup.passphrase,
                allow_unsigned=True,
            )

        self.assertFalse(self.output_path.exists())


def test_restore_task_creates_a_folder_for_a_single_file_backup(tmp_path: Path) -> None:
    payload = b"restore folder semantics"
    phrase = "restore test phrase"
    document = _single_file_document(payload, "note.txt")
    backup = _EncryptedBackup(encrypt_quickly(document, phrase), phrase)
    source = tmp_path / "payloads.txt"
    _write_codes(source, [*backup.pages(chunk_size=500), backup.signature()])
    destination = tmp_path / "recovered"
    state = RestoreTaskState(payloads_file=source, passphrase=phrase, output_path=destination)
    assert state.validate_task().ready
    wrong_phrase = RestoreTaskState(payloads_file=source, passphrase="incorrect test phrase")
    with pytest.raises(ValueError):
        inspect_restore_inventory(wrong_phrase.to_recovery_request())
    assert not destination.exists()
    inventory = inspect_restore_inventory(replace(state.to_recovery_request(), output_path=None))
    assert inventory.authenticated
    assert inventory.files == (("note.txt", len(payload)),)
    assert not destination.exists()
    assert payload not in repr(inventory).encode()
    result = state.execute()
    assert result.ok
    assert result.output_paths == (destination / "note.txt",)
    assert (destination / "note.txt").read_bytes() == payload
    assert any(
        issue.code == "RESTORE_DESTINATION_INVALID" for issue in state.validate_task().issues
    )


def _write_signed_backup(
    folder: Path, payload: bytes, *, chunk_size: int
) -> tuple[str, _EncryptedBackup]:
    backup = _encrypt_with_new_passphrase(_single_file_document(payload))
    pages = [*backup.pages(chunk_size=chunk_size), backup.signature()]
    return _write_codes(folder / "frames.txt", pages), backup


def test_recover_with_the_codes_of_more_shards_than_needed(tmp_path: Path) -> None:
    payload = b"integration shard payloads"
    codes, backup = _write_signed_backup(tmp_path, payload, chunk_size=12)
    output_path = tmp_path / "recovered.bin"

    _recover(
        output_path,
        payloads_file=codes,
        shard_payload_files=[_write_codes(tmp_path / "shard_frames.txt", backup.shards())],
    )

    assert output_path.read_bytes() == payload


def test_recover_with_the_text_of_recovery_sheets(tmp_path: Path) -> None:
    payload = b"shard fallback recovery"
    codes, backup = _write_signed_backup(tmp_path, payload, chunk_size=10)
    output_path = tmp_path / "recovered.bin"

    _recover(
        output_path,
        payloads_file=codes,
        shard_text_files=[
            _write_text(tmp_path / f"shard_{number}.txt", shard)
            for number, shard in enumerate(backup.shards()[:2], start=1)
        ],
    )

    assert output_path.read_bytes() == payload
