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

from ethernity.crypto.document_identity import doc_hash_from_ciphertext
from ethernity.formats.document_codec import build_manifest_and_payload, encode_backup_document
from ethernity.formats.manifest import BackupFile
from ethernity.workflows.recovery.execution import decrypt_manifest_extract_selection
from ethernity.workflows.recovery.source_state import recovery_source_fields
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.events import CommandError as ApiCommandError
from tests.support.backups import encrypt_quickly, recovery_plan


class TestRecoverExecution(unittest.TestCase):
    def test_decrypt_manifest_extract_selection_rejects_root_signing_key_mismatch(self) -> None:
        manifest, payload = build_manifest_and_payload(
            (BackupFile(path="a.txt", data=b"root", mtime=1),),
            sealed=False,
            signing_seed=b"\x33" * 32,
            input_origin="file",
            input_roots=(),
        )
        plaintext = encode_backup_document(payload, manifest)
        ciphertext = encrypt_quickly(plaintext, "secret")
        plan = recovery_plan(
            ciphertext,
            passphrase="secret",
            signing_seed=b"\x77" * 32,
            source=recovery_source_fields("QR payloads", "payloads.txt", (), ()),
        )

        with self.assertRaisesRegex(
            ValueError,
            "embedded signing seed does not match the verified root AUTH signing key",
        ):
            decrypt_manifest_extract_selection(plan, debug=False)

    def test_decrypt_manifest_extract_selection_rejects_unexpected_root_head(self) -> None:
        signing_seed = b"\x33" * 32
        manifest, payload = build_manifest_and_payload(
            (BackupFile(path="a.txt", data=b"root", mtime=1),),
            sealed=False,
            signing_seed=signing_seed,
            input_origin="file",
            input_roots=(),
        )
        plaintext = encode_backup_document(payload, manifest)
        ciphertext = encrypt_quickly(plaintext, "secret")
        doc_hash = doc_hash_from_ciphertext(ciphertext)
        plan = recovery_plan(
            ciphertext,
            passphrase="secret",
            signing_seed=signing_seed,
            expected_head_doc_hash="aa" * 32,
            source=recovery_source_fields("QR payloads", "payloads.txt", (), ()),
        )

        with self.assertRaises(ApiCommandError) as caught:
            decrypt_manifest_extract_selection(plan, debug=False)

        self.assertEqual(caught.exception.code, issue_codes.RECOVERY_HEAD_UNTRUSTED)
        self.assertEqual(caught.exception.details["validated_head_index"], 0)
        self.assertEqual(caught.exception.details["validated_head_doc_hash"], doc_hash.hex())
