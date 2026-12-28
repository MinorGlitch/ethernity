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
import unittest
from typing import cast

import cbor2

from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE, LEGACY_SHARD_VERSION, SHARD_VERSION
from ethernity.crypto.signing import (
    AUTH_VERSION,
    SHARD_SET_ID_LEN,
    decode_auth_payload,
    encode_auth_payload,
    generate_signing_keypair,
    sign_auth,
    sign_shard,
    verify_auth,
    verify_shard,
)
from ethernity.encoding.framing import DOC_ID_LEN, FrameType
from ethernity.workflows.backup.execution import _create_auth_frame

TEST_SHARD_SET_ID = b"s" * SHARD_SET_ID_LEN


class TestSigning(unittest.TestCase):
    def test_auth_payload_encodes_to_map(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        encoded = encode_auth_payload(doc_hash, sign_pub=sign_pub, signature=signature)
        decoded = cbor2.loads(encoded)
        self.assertIsInstance(decoded, dict)
        self.assertEqual(decoded["version"], AUTH_VERSION)
        self.assertIn("hash", decoded)
        self.assertIn("pub", decoded)
        self.assertIn("sig", decoded)

    def test_auth_payload_encoding_is_deterministic(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        first = encode_auth_payload(doc_hash, sign_pub=sign_pub, signature=signature)
        second = encode_auth_payload(doc_hash, sign_pub=sign_pub, signature=signature)
        self.assertEqual(first, second)

    def test_auth_sign_verify(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        self.assertTrue(verify_auth(doc_hash, sign_pub=sign_pub, signature=signature))
        bad_hash = hashlib.blake2b(b"other", digest_size=32).digest()
        self.assertFalse(verify_auth(bad_hash, sign_pub=sign_pub, signature=signature))
        _, other_pub = generate_signing_keypair()
        self.assertFalse(verify_auth(doc_hash, sign_pub=other_pub, signature=signature))

    def test_auth_frame_of_a_backup_holds_a_valid_signature(self) -> None:
        doc_id = b"\x10" * DOC_ID_LEN
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()

        frame = _create_auth_frame(doc_id, doc_hash, sign_priv, sign_pub)

        self.assertEqual(frame.frame_type, FrameType.AUTH)
        self.assertEqual((frame.doc_id, frame.index, frame.total), (doc_id, 0, 1))
        payload = decode_auth_payload(frame.data)
        self.assertEqual((payload.doc_hash, payload.sign_pub), (doc_hash, sign_pub))
        self.assertTrue(verify_auth(doc_hash, sign_pub=sign_pub, signature=payload.signature))

    def test_shard_sign_verify(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        share = b"share-bytes"
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=9,
            share=share,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        self.assertTrue(
            verify_shard(
                doc_hash,
                shard_version=SHARD_VERSION,
                key_type=KEY_TYPE_PASSPHRASE,
                threshold=2,
                share_count=3,
                share_index=1,
                secret_len=9,
                share=share,
                shard_set_id=TEST_SHARD_SET_ID,
                sign_pub=sign_pub,
                signature=signature,
            )
        )
        self.assertFalse(
            verify_shard(
                doc_hash,
                shard_version=SHARD_VERSION,
                key_type=KEY_TYPE_PASSPHRASE,
                threshold=2,
                share_count=3,
                share_index=2,
                secret_len=9,
                share=share,
                shard_set_id=TEST_SHARD_SET_ID,
                sign_pub=sign_pub,
                signature=signature,
            )
        )

    def test_legacy_shard_sign_verify(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        share = b"share-bytes"
        signature = sign_shard(
            doc_hash,
            shard_version=LEGACY_SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=9,
            share=share,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        self.assertTrue(
            verify_shard(
                doc_hash,
                shard_version=LEGACY_SHARD_VERSION,
                key_type=KEY_TYPE_PASSPHRASE,
                threshold=2,
                share_count=3,
                share_index=1,
                secret_len=9,
                share=share,
                sign_pub=sign_pub,
                signature=signature,
            )
        )

    def test_auth_payload_roundtrip(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        encoded = encode_auth_payload(doc_hash, sign_pub=sign_pub, signature=signature)
        decoded = decode_auth_payload(encoded)
        self.assertEqual(decoded.doc_hash, doc_hash)
        self.assertEqual(decoded.sign_pub, sign_pub)
        self.assertEqual(decoded.signature, signature)

    def test_encode_auth_payload_rejects_non_bytes_hash(self) -> None:
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(
            hashlib.blake2b(b"ciphertext", digest_size=32).digest(),
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        with self.assertRaisesRegex(ValueError, "doc_hash must be bytes"):
            encode_auth_payload(
                cast(bytes, "a" * 32),
                sign_pub=sign_pub,
                signature=signature,
            )

    def test_decode_auth_payload_rejects_boolean_version(self) -> None:
        payload = {
            "version": True,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "sig": b"\x00" * 64,
        }
        with self.assertRaisesRegex(ValueError, "auth version must be an int"):
            decode_auth_payload(cbor2.dumps(payload, canonical=True))

    def test_decode_auth_payload_ignores_unknown_keys(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        payload = {
            "version": AUTH_VERSION,
            "hash": doc_hash,
            "pub": sign_pub,
            "sig": signature,
            "extra": b"ignored",
        }
        decoded = decode_auth_payload(cbor2.dumps(payload, canonical=True))
        self.assertEqual(decoded.doc_hash, doc_hash)
        self.assertEqual(decoded.sign_pub, sign_pub)
        self.assertEqual(decoded.signature, signature)

    def test_decode_auth_payload_rejects_nondeterministic_cbor(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        payload = {
            "version": AUTH_VERSION,
            "hash": doc_hash,
            "pub": sign_pub,
            "sig": signature,
        }
        nondeterministic = cbor2.dumps(payload, canonical=False)
        deterministic = cbor2.dumps(payload, canonical=True)
        self.assertNotEqual(nondeterministic, deterministic)
        with self.assertRaisesRegex(ValueError, "deterministic CBOR"):
            decode_auth_payload(nondeterministic)

    def test_decode_auth_payload_rejects_indefinite_length_map(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_auth(doc_hash, sign_pub=sign_pub, sign_priv=sign_priv)
        payload = b"".join(
            [
                b"\xbf",
                b"\x67version",
                b"\x01",
                b"\x64hash",
                b"\x58\x20",
                doc_hash,
                b"\x63pub",
                b"\x58\x20",
                sign_pub,
                b"\x63sig",
                b"\x58\x40",
                signature,
                b"\xff",
            ]
        )
        with self.assertRaisesRegex(ValueError, "deterministic CBOR"):
            decode_auth_payload(payload)


if __name__ == "__main__":
    unittest.main()
