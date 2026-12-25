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
from dataclasses import replace
from pathlib import Path

import pytest
import segno

from ethernity.config.install import DEFAULT_CONFIG_PATH
from ethernity.crypto import encrypt_bytes_with_passphrase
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
from tests.test_support import suppress_output

TEST_SIGNING_SEED = b"\x11" * 32


def _qr_payload_text(frame: Frame) -> str:
    payload = encode_qr_payload(encode_frame(frame))
    if isinstance(payload, bytes):
        return payload.decode("ascii")
    return payload


def _auth_frame(*, doc_id: bytes, doc_hash: bytes, sign_priv: bytes, sign_pub: bytes) -> Frame:
    signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
    return Frame(
        version=VERSION,
        frame_type=FrameType.AUTH,
        doc_id=doc_id,
        index=0,
        total=1,
        data=encode_auth_payload(doc_hash, sign_pub=sign_pub, signature=signature),
    )


def _run_recover(args: RecoveryRequest) -> None:
    plan = prepare_recover_plan(args)
    execute_recover_plan(plan)


class TestIntegrationRecover(unittest.TestCase):
    def test_recover_from_frames_via_cli(self) -> None:
        payload = b"hello integration"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            manifest = build_single_file_manifest(
                "payload.bin",
                payload,
                signing_seed=TEST_SIGNING_SEED,
            )
            backup_document = encode_backup_document(payload, manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            frames = chunk_payload(
                ciphertext,
                doc_id=doc_id,
                frame_type=FrameType.MAIN_DOCUMENT,
                chunk_size=8,
            )
            frames_path = tmp_path / "frames.txt"
            frames_path.write_text(
                "\n".join(_qr_payload_text(frame) for frame in frames),
                encoding="utf-8",
            )
            output_path = tmp_path / "out.bin"

            args = RecoveryRequest(
                recovery_text_file=None,
                payloads_file=str(frames_path),
                scan_paths=[],
                passphrase=passphrase,
                shard_text_files=[],
                shard_payload_files=[],
                output_path=str(output_path),
                allow_unsigned=True,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with suppress_output():
                _run_recover(args)
            self.assertEqual(output_path.read_bytes(), payload)

    def test_recover_from_fallback_via_cli(self) -> None:
        payload = b"fallback integration"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            manifest = build_single_file_manifest(
                "payload.bin",
                payload,
                signing_seed=TEST_SIGNING_SEED,
            )
            backup_document = encode_backup_document(payload, manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            frame = Frame(
                version=VERSION,
                frame_type=FrameType.MAIN_DOCUMENT,
                doc_id=doc_id,
                index=0,
                total=1,
                data=ciphertext,
            )
            lines = format_zbase32_lines(
                encode_zbase32(encode_frame(frame)),
                group_size=4,
                line_length=80,
                line_count=None,
            )
            fallback_path = tmp_path / "fallback.txt"
            fallback_path.write_text("\n".join(lines), encoding="utf-8")
            output_path = tmp_path / "out.bin"

            args = RecoveryRequest(
                recovery_text_file=str(fallback_path),
                payloads_file=None,
                scan_paths=[],
                passphrase=passphrase,
                shard_text_files=[],
                shard_payload_files=[],
                output_path=str(output_path),
                allow_unsigned=True,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with suppress_output():
                _run_recover(args)
            self.assertEqual(output_path.read_bytes(), payload)

    def test_recover_from_scan_image(self) -> None:
        payload = b"scan integration"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            manifest = build_single_file_manifest(
                "payload.bin",
                payload,
                signing_seed=TEST_SIGNING_SEED,
            )
            backup_document = encode_backup_document(payload, manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            frames = chunk_payload(
                ciphertext,
                doc_id=doc_id,
                frame_type=FrameType.MAIN_DOCUMENT,
                chunk_size=len(ciphertext),
            )
            frame_payloads = [_qr_payload_text(frame) for frame in frames]
            qr_path = tmp_path / "qr.png"
            qr = segno.make(frame_payloads[0], error="Q")
            qr.save(str(qr_path), kind="png", scale=4, border=2)
            output_path = tmp_path / "out.bin"

            args = RecoveryRequest(
                recovery_text_file=None,
                payloads_file=None,
                scan_paths=[str(qr_path)],
                passphrase=passphrase,
                shard_text_files=[],
                shard_payload_files=[],
                output_path=str(output_path),
                allow_unsigned=True,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with suppress_output():
                _run_recover(args)
            self.assertEqual(output_path.read_bytes(), payload)

    def test_recover_multi_file_output_dir(self) -> None:
        parts = [
            BackupFile(path="alpha.txt", data=b"alpha", mtime=1),
            BackupFile(path="beta/beta.txt", data=b"beta", mtime=2),
        ]
        manifest, payload = build_manifest_and_payload(
            parts, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            backup_document = encode_backup_document(payload, manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            frame = Frame(
                version=VERSION,
                frame_type=FrameType.MAIN_DOCUMENT,
                doc_id=doc_id,
                index=0,
                total=1,
                data=ciphertext,
            )
            lines = format_zbase32_lines(
                encode_zbase32(encode_frame(frame)),
                group_size=4,
                line_length=80,
                line_count=None,
            )
            fallback_path = tmp_path / "fallback.txt"
            fallback_path.write_text("\n".join(lines), encoding="utf-8")
            output_dir = tmp_path / "out"

            args = RecoveryRequest(
                recovery_text_file=str(fallback_path),
                payloads_file=None,
                scan_paths=[],
                passphrase=passphrase,
                shard_text_files=[],
                shard_payload_files=[],
                output_path=str(output_dir),
                allow_unsigned=True,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with suppress_output():
                _run_recover(args)

            self.assertEqual((output_dir / "alpha.txt").read_bytes(), b"alpha")
            self.assertEqual((output_dir / "beta" / "beta.txt").read_bytes(), b"beta")

    def test_recover_rejects_gzip_payload_with_trailing_bytes(self) -> None:
        raw_payload = b"gzip trailing integration" * 32
        parts = [BackupFile(path="payload.bin", data=raw_payload, mtime=None)]
        manifest, payload = build_manifest_and_payload(
            parts,
            sealed=False,
            created_at=0.0,
            signing_seed=TEST_SIGNING_SEED,
        )
        encoded_payload, payload_codec = encode_payload_for_manifest(
            payload,
            mode=PAYLOAD_CODEC_GZIP,
        )
        manifest = replace(
            manifest,
            payload_codec=payload_codec,
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            backup_document = encode_backup_document(encoded_payload + b"junk", manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            frames = chunk_payload(
                ciphertext,
                doc_id=doc_id,
                frame_type=FrameType.MAIN_DOCUMENT,
                chunk_size=64,
            )
            frames_path = tmp_path / "frames.txt"
            frames_path.write_text(
                "\n".join(_qr_payload_text(frame) for frame in frames),
                encoding="utf-8",
            )
            output_path = tmp_path / "out.bin"

            args = RecoveryRequest(
                recovery_text_file=None,
                payloads_file=str(frames_path),
                scan_paths=[],
                passphrase=passphrase,
                shard_text_files=[],
                shard_payload_files=[],
                output_path=str(output_path),
                allow_unsigned=True,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with self.assertRaisesRegex(ValueError, "trailing data"):
                with suppress_output():
                    _run_recover(args)
            self.assertFalse(output_path.exists())

    def test_recover_with_multiple_key_document_frames_same_doc_id(self) -> None:
        payload = b"integration shard payloads"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            manifest = build_single_file_manifest(
                "payload.bin",
                payload,
                signing_seed=TEST_SIGNING_SEED,
            )
            backup_document = encode_backup_document(payload, manifest)
            ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)
            doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
            doc_id = doc_hash[:DOC_ID_LEN]
            sign_priv = TEST_SIGNING_SEED
            sign_pub = derive_public_key(sign_priv)
            auth_frame = _auth_frame(
                doc_id=doc_id,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )

            frames = chunk_payload(
                ciphertext,
                doc_id=doc_id,
                frame_type=FrameType.MAIN_DOCUMENT,
                chunk_size=8,
            )
            frames_path = tmp_path / "frames.txt"
            frames_path.write_text(
                "\n".join(_qr_payload_text(frame) for frame in frames),
                encoding="utf-8",
            )

            if passphrase is None:
                self.fail("expected generated passphrase")

            shares = split_passphrase(
                passphrase,
                threshold=2,
                shares=3,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )
            shard_frames = [
                Frame(
                    version=VERSION,
                    frame_type=FrameType.KEY_DOCUMENT,
                    doc_id=doc_id,
                    index=0,
                    total=1,
                    data=encode_shard_payload(shares[0]),
                ),
                Frame(
                    version=VERSION,
                    frame_type=FrameType.KEY_DOCUMENT,
                    doc_id=doc_id,
                    index=0,
                    total=1,
                    data=encode_shard_payload(shares[1]),
                ),
            ]
            shard_frames_path = tmp_path / "shard_frames.txt"
            shard_frames_path.write_text(
                "\n".join(_qr_payload_text(frame) for frame in shard_frames),
                encoding="utf-8",
            )
            frames_path.write_text(
                "\n".join(
                    [*(_qr_payload_text(frame) for frame in frames), _qr_payload_text(auth_frame)]
                ),
                encoding="utf-8",
            )
            output_path = tmp_path / "out.bin"

            args = RecoveryRequest(
                recovery_text_file=None,
                payloads_file=str(frames_path),
                scan_paths=[],
                passphrase=None,
                shard_text_files=[],
                shard_payload_files=[str(shard_frames_path)],
                output_path=str(output_path),
                allow_unsigned=False,
                config_path=str(DEFAULT_CONFIG_PATH),
            )
            with suppress_output():
                _run_recover(args)
            self.assertEqual(output_path.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()


def test_restore_task_creates_a_folder_for_a_single_file_backup(tmp_path: Path) -> None:
    payload = b"restore folder semantics"
    manifest = build_single_file_manifest("note.txt", payload, signing_seed=TEST_SIGNING_SEED)
    document = encode_backup_document(payload, manifest)
    ciphertext, phrase = encrypt_bytes_with_passphrase(document, passphrase="restore test phrase")
    doc_hash = hashlib.blake2b(ciphertext, digest_size=32).digest()
    doc_id = doc_hash[:DOC_ID_LEN]
    frames = chunk_payload(
        ciphertext,
        doc_id=doc_id,
        frame_type=FrameType.MAIN_DOCUMENT,
        chunk_size=500,
    )
    frames.append(
        _auth_frame(
            doc_id=doc_id,
            doc_hash=doc_hash,
            sign_priv=TEST_SIGNING_SEED,
            sign_pub=derive_public_key(TEST_SIGNING_SEED),
        )
    )
    source = tmp_path / "payloads.txt"
    source.write_text("\n".join(_qr_payload_text(frame) for frame in frames))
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
