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

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ethernity.config import AppConfig
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.core.models import DocumentPlan
from ethernity.crypto import decrypt_bytes
from ethernity.crypto.signing import generate_signing_keypair
from ethernity.formats.document_codec import decode_backup_document, extract_payloads
from ethernity.qr.codec import QrConfig
from ethernity.render.types import DocumentOrigin
from ethernity.workflows.backup import execution
from ethernity.workflows.backup.execution import _prepare_backup_document
from ethernity.workflows.shared.operation_types import InputFile
from tests.support.quick_age import encrypt_quickly


class TestCompressedBackupSizeLimits(unittest.TestCase):
    def test_large_compressible_payload_recovers_when_ciphertext_fits(self) -> None:
        sign_priv, _ = generate_signing_keypair()
        raw_payload = b"A" * (MAX_CIPHERTEXT_BYTES + 200_000)
        input_files = [InputFile(None, "large.txt", raw_payload, None)]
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
