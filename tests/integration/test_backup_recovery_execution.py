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
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ethernity.config import AppConfig
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.core.models import DocumentPlan
from ethernity.crypto import decrypt_bytes, encrypt_bytes_with_passphrase
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.signing import (
    decode_auth_payload,
    generate_signing_keypair,
    verify_auth,
)
from ethernity.encoding.framing import DOC_ID_LEN, FrameType
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    decode_backup_document,
    encode_backup_document,
    extract_payloads,
)
from ethernity.formats.manifest import PAYLOAD_CODEC_GZIP, PAYLOAD_CODEC_RAW, BackupFile
from ethernity.qr.codec import QrConfig
from ethernity.render.types import DocumentOrigin
from ethernity.workflows.backup import execution
from ethernity.workflows.backup.execution import (
    _create_auth_frame,
    _prepare_backup_document,
)
from ethernity.workflows.recovery.execution import decrypt_manifest_extract_selection
from ethernity.workflows.recovery.models import RecoveryUnlockStatus
from ethernity.workflows.recovery.planning import RecoveryPlan
from ethernity.workflows.recovery.source_state import LoadedRecoverySource, RecoverySourceFields
from ethernity.workflows.shared.operation_types import InputFile
from tests.support.quick_age import encrypt_quickly


class StubInputFile:
    """In-memory input file used by backup execution tests."""

    def __init__(self, relative_path: str, data: bytes, mtime: int | None = None) -> None:
        self.relative_path = relative_path
        self.data = data
        self.mtime = mtime


class TestBackupDocumentEncoding(unittest.TestCase):
    def test_basic_backup_document_encoding(self) -> None:
        """Encode and decode a backup containing one input file."""
        sign_priv, sign_pub = generate_signing_keypair()
        input_files = [
            StubInputFile("test.txt", b"hello world", mtime=1234),
        ]
        plan = DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None)

        backup_document, payload = _prepare_backup_document(
            input_files, plan, sign_priv, "file", []
        )

        # Check that the encoded backup can be decoded.
        manifest, decoded_payload = decode_backup_document(backup_document)
        self.assertEqual(decoded_payload, b"hello world")
        self.assertEqual(len(manifest.files), 1)
        self.assertEqual(manifest.files[0].path, "test.txt")
        self.assertEqual(manifest.signing_seed, sign_priv)

    def test_sealed_backup_document(self) -> None:
        """Sealed backups omit the signing seed."""
        sign_priv, sign_pub = generate_signing_keypair()
        input_files = [
            StubInputFile("sealed.txt", b"sealed content"),
        ]
        plan = DocumentPlan(sealed=True, sharding=None, signing_seed_sharding=None)

        backup_document, payload = _prepare_backup_document(
            input_files, plan, sign_priv, "file", []
        )

        manifest, _ = decode_backup_document(backup_document)
        self.assertTrue(manifest.sealed)
        self.assertIsNone(manifest.signing_seed)

    def test_multiple_files(self) -> None:
        """Encode a backup containing multiple files."""
        sign_priv, sign_pub = generate_signing_keypair()
        input_files = [
            StubInputFile("file1.txt", b"content1", mtime=100),
            StubInputFile("dir/file2.txt", b"content2", mtime=200),
            StubInputFile("file3.bin", b"content3", mtime=300),
        ]
        plan = DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None)

        backup_document, payload = _prepare_backup_document(
            input_files, plan, sign_priv, "mixed", ["input"]
        )

        manifest, decoded_payload = decode_backup_document(backup_document)
        self.assertEqual(len(manifest.files), 3)
        self.assertEqual(decoded_payload, b"content2content1content3")
        paths = [f.path for f in manifest.files]
        self.assertEqual(paths, ["dir/file2.txt", "file1.txt", "file3.bin"])

    def test_prepare_backup_document_forced_raw_mode_sets_raw_codec(self) -> None:
        sign_priv, _ = generate_signing_keypair()
        raw_payload = b"A" * 4096
        input_files = [StubInputFile("large.txt", raw_payload)]
        plan = DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None)

        backup_document, _ = _prepare_backup_document(
            input_files,
            plan,
            sign_priv,
            "file",
            [],
            payload_codec_mode=PAYLOAD_CODEC_RAW,
        )

        manifest, encoded_payload = decode_backup_document(backup_document)
        self.assertEqual(manifest.payload_codec, PAYLOAD_CODEC_RAW)
        self.assertIsNone(manifest.payload_raw_len)
        extracted = extract_payloads(manifest, encoded_payload)
        self.assertEqual(extracted[0][1], raw_payload)

    def test_prepare_backup_document_forced_gzip_mode_sets_gzip_codec(self) -> None:
        sign_priv, _ = generate_signing_keypair()
        raw_payload = os.urandom(4096)
        input_files = [StubInputFile("large.bin", raw_payload)]
        plan = DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None)

        backup_document, _ = _prepare_backup_document(
            input_files,
            plan,
            sign_priv,
            "file",
            [],
            payload_codec_mode=PAYLOAD_CODEC_GZIP,
        )

        manifest, encoded_payload = decode_backup_document(backup_document)
        self.assertEqual(manifest.payload_codec, PAYLOAD_CODEC_GZIP)
        self.assertEqual(manifest.payload_raw_len, len(raw_payload))
        extracted = extract_payloads(manifest, encoded_payload)
        self.assertEqual(extracted[0][1], raw_payload)


class TestBackupAuthFrameCreation(unittest.TestCase):
    def test_auth_frame_creation(self) -> None:
        """Test basic auth frame creation."""
        sign_priv, sign_pub = generate_signing_keypair()
        doc_id = b"\x10" * DOC_ID_LEN
        doc_hash = hashlib.blake2b(b"test", digest_size=32).digest()

        frame = _create_auth_frame(doc_id, doc_hash, sign_priv, sign_pub)

        self.assertEqual(frame.frame_type, FrameType.AUTH)
        self.assertEqual(frame.doc_id, doc_id)
        self.assertEqual(frame.index, 0)
        self.assertEqual(frame.total, 1)

    def test_auth_frame_verifiable(self) -> None:
        """Test that auth frame signature can be verified."""
        sign_priv, sign_pub = generate_signing_keypair()
        doc_id = b"\x20" * DOC_ID_LEN
        doc_hash = hashlib.blake2b(b"important data", digest_size=32).digest()

        frame = _create_auth_frame(doc_id, doc_hash, sign_priv, sign_pub)

        # Decode the auth payload and verify signature
        auth_payload = decode_auth_payload(frame.data)
        self.assertEqual(auth_payload.doc_hash, doc_hash)
        self.assertEqual(auth_payload.sign_pub, sign_pub)

        # Verify the signature is valid
        is_valid = verify_auth(doc_hash, sign_pub=sign_pub, signature=auth_payload.signature)
        self.assertTrue(is_valid)

    def test_auth_frame_invalid_signature_fails(self) -> None:
        """Test that wrong signature fails verification."""
        sign_priv, sign_pub = generate_signing_keypair()
        _other_priv, other_pub = generate_signing_keypair()
        doc_id = b"\x30" * DOC_ID_LEN
        doc_hash = hashlib.blake2b(b"data", digest_size=32).digest()

        frame = _create_auth_frame(doc_id, doc_hash, sign_priv, sign_pub)
        auth_payload = decode_auth_payload(frame.data)

        # Verify with wrong public key fails
        is_valid = verify_auth(doc_hash, sign_pub=other_pub, signature=auth_payload.signature)
        self.assertFalse(is_valid)


class TestRecoveryExecutionRoundTrip(unittest.TestCase):
    def test_decrypt_manifest_extract_selection_integration(self) -> None:
        """Test decrypt_manifest_extract_selection with real encryption using full RecoveryPlan."""
        # Create test data
        payload = b"test recovery content"
        parts = [BackupFile(path="recovered.txt", data=payload, mtime=None)]
        signing_seed, _ = generate_signing_keypair()
        manifest, payload_out = build_manifest_and_payload(
            parts,
            sealed=False,
            created_at=0.0,
            signing_seed=signing_seed,
        )
        backup_document = encode_backup_document(payload_out, manifest)

        # Encrypt the backup document.
        ciphertext, passphrase = encrypt_bytes_with_passphrase(backup_document, passphrase=None)

        # Get doc_id and doc_hash from ciphertext
        doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)

        # Create recovery plan with all required fields
        plan = RecoveryPlan(
            loaded_source=LoadedRecoverySource((), (), (), None, None),
            ciphertext=ciphertext,
            doc_id=doc_id,
            doc_hash=doc_hash,
            unlock=RecoveryUnlockStatus(
                mode="passphrase",
                passphrase_provided=True,
                validated_shard_count=0,
                required_shard_threshold=None,
                satisfied=True,
                resolved_passphrase=passphrase,
            ),
            blocking_issues=(),
            auth_payload=None,
            auth_status="unsigned",
            allow_unsigned=True,
            output_path=None,
            source=RecoverySourceFields(
                input_label=None,
                input_detail=None,
                main_frames=(),
                auth_frames=(),
                shard_frames=(),
                shard_fallback_files=(),
                shard_payloads_file=(),
                shard_scan=(),
            ),
        )

        # Decrypt and extract
        extracted = decrypt_manifest_extract_selection(plan).extracted

        self.assertEqual(len(extracted), 1)
        manifest_file, data = extracted[0]
        self.assertEqual(manifest_file.path, "recovered.txt")
        self.assertEqual(data, payload)


class TestCompressedBackupSizeLimits(unittest.TestCase):
    def test_large_compressible_payload_recovers_when_ciphertext_fits(self) -> None:
        sign_priv, _ = generate_signing_keypair()
        raw_payload = b"A" * (MAX_CIPHERTEXT_BYTES + 200_000)
        input_files = [StubInputFile("large.txt", raw_payload)]
        plan = DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None)

        backup_document, _ = _prepare_backup_document(input_files, plan, sign_priv, "file", [])
        ciphertext = encrypt_quickly(backup_document, "test passphrase")
        self.assertLessEqual(len(ciphertext), MAX_CIPHERTEXT_BYTES)

        plaintext = decrypt_bytes(ciphertext, passphrase="test passphrase")
        manifest, encoded_payload = decode_backup_document(plaintext)
        extracted = extract_payloads(manifest, encoded_payload)
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0][1], raw_payload)

    def test_incompressible_payload_that_exceeds_the_limit_is_neither_saved_nor_read(self) -> None:
        raw_payload = os.urandom(MAX_CIPHERTEXT_BYTES + 50_000)
        encrypted: list[bytes] = []

        def encrypt(data: bytes, *, passphrase: str, passphrase_words: int | None):
            encrypted.append(encrypt_quickly(data, passphrase))
            return encrypted[-1], passphrase

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(execution, "encrypt_bytes_with_passphrase", encrypt),
        ):
            output_dir = Path(folder) / "backup"
            with self.assertRaisesRegex(ValueError, "^ciphertext exceeds MAX_CIPHERTEXT_BYTES "):
                execution.run_backup(
                    input_files=[InputFile(None, "large.bin", raw_payload, 0)],
                    base_dir=None,
                    output_dir=output_dir,
                    plan=DocumentPlan(sealed=False, sharding=None, signing_seed_sharding=None),
                    passphrase="test passphrase",
                    config=AppConfig(
                        design_name="sentinel",
                        paper_size="A4",
                        qr_config=QrConfig(),
                        qr_chunk_size=1024,
                    ),
                    render_origin=DocumentOrigin(kind="root_backup"),
                )
            self.assertFalse(output_dir.exists())

        [ciphertext] = encrypted
        self.assertGreater(len(ciphertext), MAX_CIPHERTEXT_BYTES)
        with self.assertRaisesRegex(ValueError, "^ciphertext exceeds the hard limit "):
            decrypt_bytes(ciphertext, passphrase="test passphrase")


if __name__ == "__main__":
    unittest.main()
