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
import random
import unittest
from dataclasses import replace

import cbor2

from ethernity.crypto.sharding import (
    KEY_TYPE_PASSPHRASE,
    KEY_TYPE_SIGNING_SEED,
    LEGACY_SHARD_VERSION,
    MAX_SHARES,
    SHARD_VERSION,
    ShardPayload,
    create_replacement_shards,
    decode_shard_payload,
    encode_shard_payload,
    recover_passphrase,
    recover_signing_seed,
    split_passphrase,
    split_signing_seed,
    validate_shard_set_consistency,
)
from ethernity.crypto.signing import SHARD_SET_ID_LEN, generate_signing_keypair, sign_shard
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.workflows.recovery.keys import passphrase_from_shard_frames

TEST_SHARD_SET_ID = b"s" * SHARD_SET_ID_LEN


class TestSharding(unittest.TestCase):
    @staticmethod
    def _legacyize_shares(shares: list[ShardPayload], *, sign_priv: bytes) -> list[ShardPayload]:
        legacy_shares: list[ShardPayload] = []
        for share in shares:
            legacy_signature = sign_shard(
                share.doc_hash,
                shard_version=LEGACY_SHARD_VERSION,
                key_type=share.key_type,
                threshold=share.threshold,
                share_count=share.share_count,
                share_index=share.share_index,
                secret_len=share.secret_len,
                share=share.share,
                shard_set_id=None,
                sign_pub=share.sign_pub,
                sign_priv=sign_priv,
            )
            legacy_shares.append(
                ShardPayload(
                    share_index=share.share_index,
                    threshold=share.threshold,
                    share_count=share.share_count,
                    key_type=share.key_type,
                    share=share.share,
                    secret_len=share.secret_len,
                    doc_hash=share.doc_hash,
                    sign_pub=share.sign_pub,
                    signature=legacy_signature,
                    version=LEGACY_SHARD_VERSION,
                    shard_set_id=None,
                )
            )
        return legacy_shares

    def test_shard_payload_encodes_to_map(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=16,
            share=b"\x01" * 16,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        payload = ShardPayload(
            share_index=1,
            threshold=2,
            share_count=3,
            key_type=KEY_TYPE_PASSPHRASE,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=doc_hash,
            sign_pub=sign_pub,
            signature=signature,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        encoded = encode_shard_payload(payload)
        decoded = cbor2.loads(encoded)
        self.assertIsInstance(decoded, dict)
        self.assertEqual(decoded["version"], SHARD_VERSION)
        self.assertIn("type", decoded)
        self.assertIn("share_count", decoded)
        self.assertIn("hash", decoded)
        self.assertIn("pub", decoded)
        self.assertIn("sig", decoded)

    def test_shard_payload_encoding_is_deterministic(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=16,
            share=b"\x01" * 16,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        payload = ShardPayload(
            share_index=1,
            threshold=2,
            share_count=3,
            key_type=KEY_TYPE_PASSPHRASE,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=doc_hash,
            sign_pub=sign_pub,
            signature=signature,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        first = encode_shard_payload(payload)
        second = encode_shard_payload(payload)
        self.assertEqual(first, second)

    def test_split_and_recover_passphrase(self) -> None:
        passphrase = "correct-horse-battery-staple"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        recovered = passphrase_from_shard_frames(
            [
                Frame(
                    version=VERSION,
                    frame_type=FrameType.KEY_DOCUMENT,
                    doc_id=b"\x11" * DOC_ID_LEN,
                    index=0,
                    total=1,
                    data=encode_shard_payload(shares[0]),
                ),
                Frame(
                    version=VERSION,
                    frame_type=FrameType.KEY_DOCUMENT,
                    doc_id=b"\x11" * DOC_ID_LEN,
                    index=0,
                    total=1,
                    data=encode_shard_payload(shares[2]),
                ),
            ],
            expected_doc_id=b"\x11" * DOC_ID_LEN,
            expected_doc_hash=doc_hash,
            expected_sign_pub=sign_pub,
            allow_unsigned=False,
        )
        self.assertEqual(recovered, passphrase)

    def test_multiple_single_frame_shards_same_doc_id_are_valid(self) -> None:
        passphrase = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        frames = [
            Frame(
                version=VERSION,
                frame_type=FrameType.KEY_DOCUMENT,
                doc_id=b"\x12" * DOC_ID_LEN,
                index=0,
                total=1,
                data=encode_shard_payload(shares[0]),
            ),
            Frame(
                version=VERSION,
                frame_type=FrameType.KEY_DOCUMENT,
                doc_id=b"\x12" * DOC_ID_LEN,
                index=0,
                total=1,
                data=encode_shard_payload(shares[1]),
            ),
        ]
        recovered = passphrase_from_shard_frames(
            frames,
            expected_doc_id=b"\x12" * DOC_ID_LEN,
            expected_doc_hash=doc_hash,
            expected_sign_pub=sign_pub,
            allow_unsigned=False,
        )
        self.assertEqual(recovered, passphrase)

    def test_recover_passphrase_requires_threshold(self) -> None:
        passphrase = "needs-two"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        with self.assertRaises(ValueError):
            recover_passphrase([shares[0]])

    def test_recover_passphrase_rejects_duplicate_indices(self) -> None:
        passphrase = "duplicate-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        with self.assertRaises(ValueError):
            recover_passphrase([shares[0], shares[0]])

    def test_replacement_replacement_shards_recovers_same_passphrase(self) -> None:
        passphrase = "compatible-replacement-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=5,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        replacements = create_replacement_shards(
            [shares[0], shares[1], shares[2]],
            count=1,
            sign_priv=sign_priv,
        )
        self.assertEqual(len(replacements), 1)
        self.assertEqual(replacements[0].share_index, 4)
        self.assertEqual(replacements[0], shares[3])
        self.assertEqual(
            encode_shard_payload(replacements[0]),
            encode_shard_payload(shares[3]),
        )
        recovered = recover_passphrase([shares[0], replacements[0]])
        self.assertEqual(recovered, passphrase)

    def test_replacement_replacement_shards_rejects_when_no_missing_slots(self) -> None:
        passphrase = "replacement-limit-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=2,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        with self.assertRaisesRegex(ValueError, "only 0 replacement shard"):
            create_replacement_shards(
                shares,
                count=1,
                sign_priv=sign_priv,
            )

    def test_replacement_replacement_shards_rejects_mixed_source_signing_keys(self) -> None:
        passphrase = "signing-key-consistency-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        mixed_share = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count,
            key_type=shares[1].key_type,
            share=shares[1].share,
            secret_len=shares[1].secret_len,
            doc_hash=shares[1].doc_hash,
            sign_pub=b"q" * 32,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaisesRegex(ValueError, "signing keys do not match"):
            create_replacement_shards(
                [shares[0], mixed_share],
                count=1,
                sign_priv=sign_priv,
            )

    def test_replacement_replacement_shards_rejects_new_signing_seed_mismatch(self) -> None:
        passphrase = "replacement-signing-key-mismatch"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        other_sign_priv, _other_sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        with self.assertRaisesRegex(ValueError, "replacement signing key must match"):
            create_replacement_shards(
                [shares[0], shares[1]],
                count=1,
                sign_priv=other_sign_priv,
            )

    def test_replacement_replacement_shards_matches_original_missing_share_randomized(self) -> None:
        rng = random.Random(20260310)
        for case_index in range(20):
            threshold = rng.randint(2, 4)
            share_count = rng.randint(threshold + 1, 6)
            passphrase = "".join(
                chr(ord("a") + rng.randrange(26)) for _ in range(rng.randint(8, 40))
            )
            doc_hash = hashlib.blake2b(
                f"ciphertext-{case_index}".encode("ascii"), digest_size=32
            ).digest()
            sign_priv, sign_pub = generate_signing_keypair()
            shares = split_passphrase(
                passphrase,
                threshold=threshold,
                shares=share_count,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )
            missing_share = shares[rng.randrange(share_count)]
            source = [share for share in shares if share.share_index != missing_share.share_index]
            replacement = create_replacement_shards(
                source,
                count=1,
                sign_priv=sign_priv,
            )[0]
            self.assertEqual(replacement, missing_share)
            self.assertEqual(
                encode_shard_payload(replacement),
                encode_shard_payload(missing_share),
            )
            recovered = recover_passphrase(source[: threshold - 1] + [replacement])
            self.assertEqual(recovered, passphrase)

    def test_replacement_replacement_shards_rejects_mixed_valid_shard_sets(self) -> None:
        passphrase = "mixed-valid-shard-sets"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        first_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        second_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )

        with self.assertRaisesRegex(ValueError, "not mutually compatible"):
            create_replacement_shards(
                [first_set[0], second_set[1], first_set[2]],
                count=1,
                sign_priv=sign_priv,
            )

    def test_recover_passphrase_rejects_mixed_valid_shard_sets_when_extra_share_available(
        self,
    ) -> None:
        passphrase = "mixed-valid-shard-sets"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        first_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        second_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )

        with self.assertRaisesRegex(ValueError, "not mutually compatible"):
            recover_passphrase([first_set[0], second_set[1], first_set[2]])

    def test_recover_passphrase_rejects_mixed_valid_shard_sets_at_exact_threshold(self) -> None:
        passphrase = "mixed-valid-shard-sets"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        first_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        second_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )

        with self.assertRaisesRegex(ValueError, "not mutually compatible"):
            recover_passphrase([first_set[0], second_set[1]])

    def test_validate_shard_set_consistency_rejects_mixed_key_types_at_exact_threshold(
        self,
    ) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        passphrase_shares = split_passphrase(
            "mixed-valid-shard-sets",
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        signing_seed_shares = split_signing_seed(
            b"\x42" * 32,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )

        with self.assertRaisesRegex(ValueError, "key types do not match"):
            validate_shard_set_consistency(
                [passphrase_shares[0], signing_seed_shares[1]],
                verify_signatures=False,
            )

    def test_replacement_replacement_shards_rejects_mixed_valid_shard_sets_at_exact_threshold(
        self,
    ) -> None:
        passphrase = "mixed-valid-shard-sets"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        first_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        second_set = split_passphrase(
            passphrase,
            threshold=2,
            shares=4,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )

        with self.assertRaisesRegex(ValueError, "not mutually compatible"):
            create_replacement_shards(
                [first_set[0], second_set[1]],
                count=1,
                sign_priv=sign_priv,
            )

    def test_decode_legacy_shard_payload_without_set_id(self) -> None:
        payload = {
            "version": LEGACY_SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "sig": b"\x00" * 64,
        }

        decoded = decode_shard_payload(cbor2.dumps(payload, canonical=True))

        self.assertEqual(decoded.version, LEGACY_SHARD_VERSION)
        self.assertIsNone(decoded.shard_set_id)

    def test_recover_signing_seed_accepts_legacy_exact_threshold_without_shard_set_id(self) -> None:
        seed = b"\x5a" * 32
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_signing_seed(
            seed,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        legacy_shares = self._legacyize_shares(shares, sign_priv=sign_priv)

        recovered = recover_signing_seed([legacy_shares[0], legacy_shares[1]])

        self.assertEqual(recovered, seed)

    def test_replacement_replacement_shards_accepts_legacy_exact_threshold_without_shard_set_id(
        self,
    ) -> None:
        passphrase = "legacy-threshold-policy"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        legacy_shares = self._legacyize_shares(shares, sign_priv=sign_priv)

        replacements = create_replacement_shards(legacy_shares[:2], count=1, sign_priv=sign_priv)

        self.assertEqual(len(replacements), 1)
        self.assertEqual(replacements[0].version, LEGACY_SHARD_VERSION)
        self.assertIsNone(replacements[0].shard_set_id)

    def test_decode_v2_shard_payload_requires_set_id(self) -> None:
        payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "sig": b"\x00" * 64,
        }

        with self.assertRaisesRegex(ValueError, "set_id"):
            decode_shard_payload(cbor2.dumps(payload, canonical=True))

    def test_decode_v2_shard_payload_rejects_invalid_set_id_length(self) -> None:
        base_payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "sig": b"\x00" * 64,
        }

        for invalid_set_id in (
            b"s" * (SHARD_SET_ID_LEN - 1),
            b"s" * (SHARD_SET_ID_LEN + 1),
        ):
            with self.subTest(length=len(invalid_set_id)):
                payload = dict(base_payload)
                payload["set_id"] = invalid_set_id
                with self.assertRaisesRegex(ValueError, "set_id"):
                    decode_shard_payload(cbor2.dumps(payload, canonical=True))

    def test_replacement_signing_seed_replacement_matches_original_missing_share_randomized(
        self,
    ) -> None:
        rng = random.Random(20260311)
        for case_index in range(20):
            threshold = rng.randint(2, 4)
            share_count = rng.randint(threshold + 1, 6)
            seed = rng.randbytes(32)
            doc_hash = hashlib.blake2b(
                f"seed-{case_index}".encode("ascii"), digest_size=32
            ).digest()
            sign_priv, sign_pub = generate_signing_keypair()
            shares = split_signing_seed(
                seed,
                threshold=threshold,
                shares=share_count,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )
            missing_share = shares[rng.randrange(share_count)]
            source = [share for share in shares if share.share_index != missing_share.share_index]
            replacement = create_replacement_shards(
                source,
                count=1,
                sign_priv=sign_priv,
            )[0]
            self.assertEqual(replacement, missing_share)
            self.assertEqual(
                encode_shard_payload(replacement),
                encode_shard_payload(missing_share),
            )
            recovered = recover_signing_seed(source[: threshold - 1] + [replacement])
            self.assertEqual(recovered, seed)

    def test_split_and_recover_signing_seed(self) -> None:
        seed = b"\x5a" * 32
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_signing_seed(
            seed,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        recovered = recover_signing_seed([shares[0], shares[2]])
        self.assertEqual(recovered, seed)

    def test_split_signing_seed_rejects_non_32_byte_seed(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        with self.assertRaisesRegex(ValueError, "signing seed must be 32 bytes"):
            split_signing_seed(
                b"x",
                threshold=2,
                shares=3,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )

    def test_recover_passphrase_rejects_share_count_mismatch(self) -> None:
        passphrase = "share-count-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        bad_payload = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count + 1,
            key_type=shares[1].key_type,
            share=shares[1].share,
            secret_len=shares[1].secret_len,
            doc_hash=shares[1].doc_hash,
            sign_pub=shares[1].sign_pub,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaises(ValueError):
            recover_passphrase([shares[0], bad_payload])

    def test_recover_passphrase_rejects_doc_hash_mismatch(self) -> None:
        passphrase = "doc-hash-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        bad_payload = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count,
            key_type=shares[1].key_type,
            share=shares[1].share,
            secret_len=shares[1].secret_len,
            doc_hash=b"x" * 32,
            sign_pub=shares[1].sign_pub,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaisesRegex(ValueError, "document hashes"):
            recover_passphrase([shares[0], bad_payload])

    def test_recover_signing_seed_rejects_signing_public_key_mismatch(self) -> None:
        seed = b"s" * 32
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        _other_sign_priv, other_sign_pub = generate_signing_keypair()
        shares = split_signing_seed(
            seed,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        bad_payload = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count,
            key_type=shares[1].key_type,
            share=shares[1].share,
            secret_len=shares[1].secret_len,
            doc_hash=shares[1].doc_hash,
            sign_pub=other_sign_pub,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaisesRegex(ValueError, "public keys"):
            recover_signing_seed([shares[0], bad_payload])

    def test_recover_signing_seed_rejects_invalid_signature(self) -> None:
        seed = b"s" * 32
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_signing_seed(
            seed,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        bad_payload = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count,
            key_type=shares[1].key_type,
            share=bytes([shares[1].share[0] ^ 1]) + shares[1].share[1:],
            secret_len=shares[1].secret_len,
            doc_hash=shares[1].doc_hash,
            sign_pub=shares[1].sign_pub,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaisesRegex(ValueError, "invalid shard signature"):
            recover_signing_seed([shares[0], bad_payload])

    def test_replacement_replacement_shards_rejects_invalid_signature(self) -> None:
        passphrase = "replacement-signature-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        bad_payload = ShardPayload(
            share_index=shares[1].share_index,
            threshold=shares[1].threshold,
            share_count=shares[1].share_count,
            key_type=shares[1].key_type,
            share=bytes([shares[1].share[0] ^ 1]) + shares[1].share[1:],
            secret_len=shares[1].secret_len,
            doc_hash=shares[1].doc_hash,
            sign_pub=shares[1].sign_pub,
            signature=shares[1].signature,
            version=shares[1].version,
            shard_set_id=shares[1].shard_set_id,
        )
        with self.assertRaisesRegex(ValueError, "invalid shard signature"):
            create_replacement_shards([shares[0], bad_payload], count=1, sign_priv=sign_priv)

    def test_shard_payload_roundtrip(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=16,
            share=b"\x01" * 16,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        payload = ShardPayload(
            share_index=1,
            threshold=2,
            share_count=3,
            key_type=KEY_TYPE_PASSPHRASE,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=doc_hash,
            sign_pub=sign_pub,
            signature=signature,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        encoded = encode_shard_payload(payload)
        decoded = decode_shard_payload(encoded)
        self.assertEqual(decoded, payload)

    def test_decode_shard_payload_ignores_unknown_keys(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        share = b"\x01" * 16
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=16,
            share=share,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        expected = ShardPayload(
            share_index=1,
            threshold=2,
            share_count=3,
            key_type=KEY_TYPE_PASSPHRASE,
            share=share,
            secret_len=16,
            doc_hash=doc_hash,
            sign_pub=sign_pub,
            signature=signature,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        payload = {
            "version": SHARD_VERSION,
            "type": expected.key_type,
            "threshold": expected.threshold,
            "share_count": expected.share_count,
            "share_index": expected.share_index,
            "length": expected.secret_len,
            "share": expected.share,
            "hash": expected.doc_hash,
            "pub": expected.sign_pub,
            "set_id": TEST_SHARD_SET_ID,
            "sig": expected.signature,
            "extra": 123,
        }
        decoded = decode_shard_payload(cbor2.dumps(payload, canonical=True))
        self.assertEqual(decoded, expected)

    def test_decode_shard_payload_rejects_nondeterministic_cbor(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        share = b"\x01" * 16
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_PASSPHRASE,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=16,
            share=share,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 2,
            "share_count": 3,
            "share_index": 1,
            "length": 16,
            "share": share,
            "hash": doc_hash,
            "pub": sign_pub,
            "set_id": TEST_SHARD_SET_ID,
            "sig": signature,
        }
        nondeterministic = cbor2.dumps(payload, canonical=False)
        deterministic = cbor2.dumps(payload, canonical=True)
        self.assertNotEqual(nondeterministic, deterministic)
        with self.assertRaisesRegex(ValueError, "deterministic CBOR"):
            decode_shard_payload(nondeterministic)

    def test_decode_rejects_threshold_or_index_exceeds_total(self) -> None:
        base_payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 2,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "set_id": TEST_SHARD_SET_ID,
            "sig": b"\x00" * 64,
        }
        # Only the numbers are wrong below: without them the same bytes are a payload.
        decode_shard_payload(cbor2.dumps(base_payload, canonical=True))
        cases = (
            ({"threshold": 3}, "shard threshold cannot exceed share_count"),
            ({"share_index": 3}, "shard share_index cannot exceed share_count"),
        )
        for override, message in cases:
            with self.subTest(override=override):
                encoded = cbor2.dumps(base_payload | override, canonical=True)
                with self.assertRaisesRegex(ValueError, message):
                    decode_shard_payload(encoded)

    def test_encode_rejects_threshold_or_index_exceeds_total(self) -> None:
        payload = ShardPayload(
            share_index=1,
            threshold=1,
            share_count=2,
            key_type=KEY_TYPE_PASSPHRASE,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=b"\x00" * 32,
            sign_pub=b"\x00" * 32,
            signature=b"\x00" * 64,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        encode_shard_payload(payload)
        with self.assertRaisesRegex(ValueError, "shard threshold cannot exceed share_count"):
            encode_shard_payload(replace(payload, threshold=3))
        with self.assertRaisesRegex(ValueError, "shard share_index cannot exceed share_count"):
            encode_shard_payload(replace(payload, share_index=3))

    def test_signing_seed_payload_roundtrip(self) -> None:
        doc_hash = hashlib.blake2b(b"payload", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        signature = sign_shard(
            doc_hash,
            shard_version=SHARD_VERSION,
            key_type=KEY_TYPE_SIGNING_SEED,
            threshold=2,
            share_count=3,
            share_index=1,
            secret_len=32,
            share=b"\x02" * 32,
            shard_set_id=TEST_SHARD_SET_ID,
            sign_pub=sign_pub,
            sign_priv=sign_priv,
        )
        payload = ShardPayload(
            share_index=1,
            threshold=2,
            share_count=3,
            key_type=KEY_TYPE_SIGNING_SEED,
            share=b"\x02" * 32,
            secret_len=32,
            doc_hash=doc_hash,
            sign_pub=sign_pub,
            signature=signature,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        encoded = encode_shard_payload(payload)
        decoded = decode_shard_payload(encoded)
        self.assertEqual(decoded, payload)

    def test_encode_shard_payload_rejects_short_signing_seed_length(self) -> None:
        payload = ShardPayload(
            share_index=1,
            threshold=1,
            share_count=1,
            key_type=KEY_TYPE_SIGNING_SEED,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=b"\x00" * 32,
            sign_pub=b"\x00" * 32,
            signature=b"\x00" * 64,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        with self.assertRaisesRegex(ValueError, "signing-seed shard length must be 32 bytes"):
            encode_shard_payload(payload)

    def test_encode_shard_payload_rejects_invalid_payload_fields(self) -> None:
        payload = ShardPayload(
            share_index=0,
            threshold=0,
            share_count=0,
            key_type=KEY_TYPE_PASSPHRASE,
            share=b"",
            secret_len=0,
            doc_hash=b"\x00",
            sign_pub=b"\x00",
            signature=b"\x00",
            shard_set_id=TEST_SHARD_SET_ID,
        )
        with self.assertRaisesRegex(ValueError, "shard threshold must be a positive int"):
            encode_shard_payload(payload)

    def test_decode_shard_payload_rejects_short_signing_seed_length(self) -> None:
        payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_SIGNING_SEED,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "set_id": TEST_SHARD_SET_ID,
            "sig": b"\x00" * 64,
        }
        with self.assertRaisesRegex(ValueError, "signing-seed shard length must be 32 bytes"):
            decode_shard_payload(cbor2.dumps(payload, canonical=True))

    def test_decode_shard_payload_rejects_boolean_version(self) -> None:
        payload = {
            "version": True,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 16,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "set_id": TEST_SHARD_SET_ID,
            "sig": b"\x00" * 64,
        }

        with self.assertRaisesRegex(ValueError, "shard version must be an int"):
            decode_shard_payload(cbor2.dumps(payload, canonical=True))

    def test_recover_signing_seed_rejects_short_length_shares(self) -> None:
        share = ShardPayload(
            share_index=1,
            threshold=1,
            share_count=1,
            key_type=KEY_TYPE_SIGNING_SEED,
            share=b"\x01" * 16,
            secret_len=16,
            doc_hash=b"\x00" * 32,
            sign_pub=b"\x00" * 32,
            signature=b"\x00" * 64,
            shard_set_id=TEST_SHARD_SET_ID,
        )
        with self.assertRaisesRegex(ValueError, "signing seed must be 32 bytes"):
            recover_signing_seed([share])

    def test_insufficient_shards(self) -> None:
        passphrase = "needs-two"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        frame = Frame(
            version=VERSION,
            frame_type=FrameType.KEY_DOCUMENT,
            doc_id=b"\x22" * DOC_ID_LEN,
            index=0,
            total=1,
            data=encode_shard_payload(shares[0]),
        )
        with self.assertRaisesRegex(ValueError, r"need at least 2 shard\(s\)"):
            passphrase_from_shard_frames(
                [frame],
                expected_doc_id=b"\x22" * DOC_ID_LEN,
                expected_doc_hash=doc_hash,
                expected_sign_pub=sign_pub,
                allow_unsigned=False,
            )

    def test_shard_doc_id_mismatch(self) -> None:
        passphrase = "doc-id-check"
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=2,
            shares=3,
            doc_hash=doc_hash,
            sign_priv=sign_priv,
            sign_pub=sign_pub,
        )
        # Enough of them, so that nothing but the document ID is wrong.
        frames = [
            Frame(
                version=VERSION,
                frame_type=FrameType.KEY_DOCUMENT,
                doc_id=b"\x33" * DOC_ID_LEN,
                index=0,
                total=1,
                data=encode_shard_payload(share),
            )
            for share in shares[:2]
        ]
        with self.assertRaisesRegex(ValueError, "shard payload doc_id does not match ciphertext"):
            passphrase_from_shard_frames(
                frames,
                expected_doc_id=b"\x44" * DOC_ID_LEN,
                expected_doc_hash=doc_hash,
                expected_sign_pub=sign_pub,
                allow_unsigned=False,
            )

    def test_decode_rejects_total_over_255(self) -> None:
        payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 2,
            "share_count": MAX_SHARES + 1,
            "share_index": 1,
            "length": 1,
            "share": b"\x01",
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "set_id": TEST_SHARD_SET_ID,
            "sig": b"\x00" * 64,
        }
        with self.assertRaises(ValueError) as ctx:
            decode_shard_payload(cbor2.dumps(payload, canonical=True))
        self.assertIn("share_count", str(ctx.exception).lower())

    def test_decode_rejects_invalid_share_length_shapes(self) -> None:
        base_payload = {
            "version": SHARD_VERSION,
            "type": KEY_TYPE_PASSPHRASE,
            "threshold": 1,
            "share_count": 1,
            "share_index": 1,
            "length": 1,
            "share": b"\x01" * 16,
            "hash": b"\x00" * 32,
            "pub": b"\x00" * 32,
            "set_id": TEST_SHARD_SET_ID,
            "sig": b"\x00" * 64,
        }
        cases = (
            {
                "name": "share-not-block-multiple",
                "override": {"share": b"\x01" * 15},
            },
            {
                "name": "length-exceeds-share",
                "override": {"length": 17},
            },
            {
                "name": "share-length-inconsistent-with-length",
                "override": {"share": b"\x01" * 32},
            },
        )
        for case in cases:
            with self.subTest(case=case["name"]):
                payload = dict(base_payload)
                payload.update(case["override"])
                with self.assertRaises(ValueError):
                    decode_shard_payload(cbor2.dumps(payload, canonical=True))

    def test_split_rejects_shares_over_255(self) -> None:
        doc_hash = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
        sign_priv, sign_pub = generate_signing_keypair()
        with self.assertRaises(ValueError):
            split_passphrase(
                "passphrase",
                threshold=2,
                shares=MAX_SHARES + 1,
                doc_hash=doc_hash,
                sign_priv=sign_priv,
                sign_pub=sign_pub,
            )


if __name__ == "__main__":
    unittest.main()
