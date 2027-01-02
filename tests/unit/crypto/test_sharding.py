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
from dataclasses import replace

import cbor2
import pytest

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
from ethernity.encoding.framing import DOC_ID_LEN
from ethernity.jobs.shared.recovery.keys import passphrase_from_shard_frames
from tests.support.backups import shard_frame

TEST_SHARD_SET_ID = b"s" * SHARD_SET_ID_LEN
DOC_HASH = hashlib.blake2b(b"ciphertext", digest_size=32).digest()
DOC_ID = b"\x11" * DOC_ID_LEN
PASSPHRASE = "correct-horse-battery-staple"
SEED = b"\x5a" * 32


@pytest.fixture
def keys() -> tuple[bytes, bytes]:
    return generate_signing_keypair()


def _split(keys: tuple[bytes, bytes], total: int = 3) -> list[ShardPayload]:
    private, public = keys
    return split_passphrase(
        PASSPHRASE, threshold=2, shares=total, doc_hash=DOC_HASH, sign_priv=private, sign_pub=public
    )


@pytest.fixture
def shares(keys) -> list[ShardPayload]:
    return _split(keys)


@pytest.fixture
def signing_shares(keys) -> list[ShardPayload]:
    private, public = keys
    return split_signing_seed(
        SEED, threshold=2, shares=3, doc_hash=DOC_HASH, sign_priv=private, sign_pub=public
    )


def _legacy(share: ShardPayload, private: bytes) -> ShardPayload:
    signature = sign_shard(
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
        sign_priv=private,
    )
    return replace(share, signature=signature, version=LEGACY_SHARD_VERSION, shard_set_id=None)


def test_frame_recovery_requires_matching_document_and_quorum(keys, shares) -> None:
    _, public = keys
    frames = [shard_frame(share, doc_id=DOC_ID) for share in (shares[0], shares[2])]

    assert (
        passphrase_from_shard_frames(
            frames,
            expected_doc_id=DOC_ID,
            expected_doc_hash=DOC_HASH,
            expected_sign_pub=public,
            allow_unsigned=False,
        )
        == PASSPHRASE
    )
    with pytest.raises(ValueError, match=r"need at least 2 shard\(s\)"):
        passphrase_from_shard_frames(
            frames[:1],
            expected_doc_id=DOC_ID,
            expected_doc_hash=DOC_HASH,
            expected_sign_pub=public,
            allow_unsigned=False,
        )
    with pytest.raises(ValueError, match="shard payload doc_id does not match ciphertext"):
        passphrase_from_shard_frames(
            frames,
            expected_doc_id=b"\x44" * DOC_ID_LEN,
            expected_doc_hash=DOC_HASH,
            expected_sign_pub=public,
            allow_unsigned=False,
        )


def test_recovery_requires_two_distinct_shares(shares) -> None:
    with pytest.raises(ValueError):
        recover_passphrase(shares[:1])
    with pytest.raises(ValueError):
        recover_passphrase([shares[0], shares[0]])


def test_replacement_fills_the_first_missing_slot(keys) -> None:
    private, _ = keys
    shares = _split(keys, total=5)
    (replacement,) = create_replacement_shards(shares[:3], count=1, sign_priv=private)
    assert replacement.share_index == 4
    assert replacement == shares[3]
    assert encode_shard_payload(replacement) == encode_shard_payload(shares[3])
    assert recover_passphrase([shares[0], replacement]) == PASSPHRASE


def test_replacement_requires_a_missing_slot(keys) -> None:
    private, _ = keys
    shares = _split(keys, total=2)
    with pytest.raises(ValueError, match="only 0 replacement shard"):
        create_replacement_shards(shares, count=1, sign_priv=private)


def test_replacement_requires_the_original_signing_key(keys, shares) -> None:
    private, _ = keys
    other_private, other_public = generate_signing_keypair()
    mixed = [shares[0], replace(shares[1], sign_pub=other_public)]
    with pytest.raises(ValueError, match="signing keys do not match"):
        create_replacement_shards(mixed, count=1, sign_priv=private)
    with pytest.raises(ValueError, match="replacement signing key must match"):
        create_replacement_shards(shares[:2], count=1, sign_priv=other_private)


@pytest.mark.parametrize("count", [2, 3], ids=["exact-threshold", "extra-share"])
def test_mixed_valid_sets_cannot_be_used_for_recovery_or_replacement(keys, count) -> None:
    private, _ = keys
    first = _split(keys, total=4)
    second = _split(keys, total=4)
    mixed = [first[0], second[1], first[2]][:count]
    with pytest.raises(ValueError, match="not mutually compatible"):
        recover_passphrase(mixed)
    with pytest.raises(ValueError, match="not mutually compatible"):
        create_replacement_shards(mixed, count=1, sign_priv=private)


def test_key_types_must_match_at_exact_threshold(shares, signing_shares) -> None:
    with pytest.raises(ValueError, match="key types do not match"):
        validate_shard_set_consistency([shares[0], signing_shares[1]], verify_signatures=False)


def test_legacy_signing_seed_recovery_at_exact_threshold(keys, signing_shares) -> None:
    private, _ = keys
    legacy = [_legacy(share, private) for share in signing_shares[:2]]
    assert recover_signing_seed(legacy) == SEED


def test_legacy_replacement_preserves_version_and_absent_set_id(keys, shares) -> None:
    private, _ = keys
    legacy = [_legacy(share, private) for share in shares[:2]]
    (replacement,) = create_replacement_shards(legacy, count=1, sign_priv=private)
    assert replacement.version == LEGACY_SHARD_VERSION
    assert replacement.shard_set_id is None


def _check_replacement(
    shares: list[ShardPayload], rng: random.Random, private: bytes
) -> list[ShardPayload]:
    index = rng.randrange(len(shares))
    missing = shares[index]
    remaining = shares[:index] + shares[index + 1 :]
    (replacement,) = create_replacement_shards(remaining, count=1, sign_priv=private)
    assert replacement == missing
    assert encode_shard_payload(replacement) == encode_shard_payload(missing)
    return [*remaining[: missing.threshold - 1], replacement]


def test_replacement_matches_missing_passphrase_share_randomized() -> None:
    rng = random.Random(20260310)
    for case_index in range(20):
        threshold = rng.randint(2, 4)
        share_count = rng.randint(threshold + 1, 6)
        passphrase = "".join(chr(ord("a") + rng.randrange(26)) for _ in range(rng.randint(8, 40)))
        doc_hash = hashlib.blake2b(
            f"ciphertext-{case_index}".encode("ascii"), digest_size=32
        ).digest()
        private, public = generate_signing_keypair()
        shares = split_passphrase(
            passphrase,
            threshold=threshold,
            shares=share_count,
            doc_hash=doc_hash,
            sign_priv=private,
            sign_pub=public,
        )
        assert recover_passphrase(_check_replacement(shares, rng, private)) == passphrase


def test_replacement_matches_missing_signing_share_randomized() -> None:
    rng = random.Random(20260311)
    for case_index in range(20):
        threshold = rng.randint(2, 4)
        share_count = rng.randint(threshold + 1, 6)
        seed = rng.randbytes(32)
        doc_hash = hashlib.blake2b(f"seed-{case_index}".encode("ascii"), digest_size=32).digest()
        private, public = generate_signing_keypair()
        shares = split_signing_seed(
            seed,
            threshold=threshold,
            shares=share_count,
            doc_hash=doc_hash,
            sign_priv=private,
            sign_pub=public,
        )
        assert recover_signing_seed(_check_replacement(shares, rng, private)) == seed


def test_split_signing_seed_rejects_non_32_byte_seed(keys) -> None:
    private, public = keys
    with pytest.raises(ValueError, match="signing seed must be 32 bytes"):
        split_signing_seed(
            b"x", threshold=2, shares=3, doc_hash=DOC_HASH, sign_priv=private, sign_pub=public
        )


def test_recover_passphrase_checks_identity_and_count(shares) -> None:
    first, second, _ = shares
    with pytest.raises(ValueError, match="share counts"):
        recover_passphrase([first, replace(second, share_count=4)])
    with pytest.raises(ValueError, match="document hashes"):
        recover_passphrase([first, replace(second, doc_hash=b"x" * 32)])


def _changed(share: ShardPayload) -> ShardPayload:
    data = share.share
    return replace(share, share=bytes([data[0] ^ 1]) + data[1:])


def test_recover_signing_seed_checks_public_key_and_signature(signing_shares) -> None:
    first, second, _ = signing_shares
    _, other_public = generate_signing_keypair()
    with pytest.raises(ValueError, match="public keys"):
        recover_signing_seed([first, replace(second, sign_pub=other_public)])
    with pytest.raises(ValueError, match="invalid shard signature"):
        recover_signing_seed([first, _changed(second)])


def test_replacement_rejects_invalid_signature(keys, shares) -> None:
    private, _ = keys
    with pytest.raises(ValueError, match="invalid shard signature"):
        create_replacement_shards([shares[0], _changed(shares[1])], count=1, sign_priv=private)


# Wire fields are specified independently of the payload encoder.
FIELDS = {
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
    "set_id": TEST_SHARD_SET_ID,
}


def _decode(fields: dict) -> ShardPayload:
    return decode_shard_payload(cbor2.dumps(fields, canonical=True))


def test_legacy_payload_is_the_only_one_without_set_id() -> None:
    fields = FIELDS.copy()
    del fields["set_id"]
    decoded = _decode(fields | {"version": LEGACY_SHARD_VERSION})
    assert decoded.version == LEGACY_SHARD_VERSION
    assert decoded.shard_set_id is None
    with pytest.raises(ValueError, match="set_id"):
        _decode(fields)


def test_decode_v2_shard_payload_rejects_invalid_set_id_length(subtests) -> None:
    for size in (SHARD_SET_ID_LEN - 1, SHARD_SET_ID_LEN + 1):
        with subtests.test(length=size), pytest.raises(ValueError, match="set_id"):
            _decode(FIELDS | {"set_id": b"s" * size})


@pytest.mark.parametrize("key_type", [KEY_TYPE_PASSPHRASE, KEY_TYPE_SIGNING_SEED])
def test_shard_payload_has_exact_keys_and_ignores_unknown_ones(keys, key_type) -> None:
    private, public = keys
    data = b"\x01" * 16 if key_type == KEY_TYPE_PASSPHRASE else b"\x02" * 32
    signature = sign_shard(
        DOC_HASH,
        shard_version=SHARD_VERSION,
        key_type=key_type,
        threshold=2,
        share_count=3,
        share_index=1,
        secret_len=len(data),
        share=data,
        shard_set_id=TEST_SHARD_SET_ID,
        sign_pub=public,
        sign_priv=private,
    )
    expected = ShardPayload(
        share_index=1,
        threshold=2,
        share_count=3,
        key_type=key_type,
        share=data,
        secret_len=len(data),
        doc_hash=DOC_HASH,
        sign_pub=public,
        signature=signature,
        shard_set_id=TEST_SHARD_SET_ID,
    )
    payload = FIELDS | {
        "type": key_type,
        "threshold": 2,
        "share_count": 3,
        "length": len(data),
        "share": data,
        "hash": DOC_HASH,
        "pub": public,
        "sig": signature,
    }
    encoded = encode_shard_payload(expected)
    assert encoded == cbor2.dumps(payload, canonical=True)
    assert decode_shard_payload(encoded) == expected
    assert _decode(payload | {"extra": 123}) == expected

    nondeterministic = cbor2.dumps(payload, canonical=False)
    assert nondeterministic != encoded
    with pytest.raises(ValueError, match="deterministic CBOR"):
        decode_shard_payload(nondeterministic)


@pytest.mark.parametrize("field", ["threshold", "share_index"])
def test_threshold_and_index_cannot_exceed_total(field) -> None:
    fields = FIELDS | {"share_count": 2}
    payload = _decode(fields)
    encode_shard_payload(payload)
    message = f"shard {field} cannot exceed share_count"
    with pytest.raises(ValueError, match=message):
        encode_shard_payload(replace(payload, **{field: 3}))
    with pytest.raises(ValueError, match=message):
        _decode(fields | {field: 3})


def test_signing_seed_must_have_32_bytes_on_decode_encode_and_recovery() -> None:
    message = "signing-seed shard length must be 32 bytes"
    with pytest.raises(ValueError, match=message):
        _decode(FIELDS | {"type": KEY_TYPE_SIGNING_SEED})
    short = replace(_decode(FIELDS), key_type=KEY_TYPE_SIGNING_SEED)
    with pytest.raises(ValueError, match=message):
        encode_shard_payload(short)
    with pytest.raises(ValueError, match="signing seed must be 32 bytes"):
        recover_signing_seed([short])


def test_encode_requires_positive_threshold() -> None:
    payload = _decode(FIELDS)
    with pytest.raises(ValueError, match="shard threshold must be a positive int"):
        encode_shard_payload(replace(payload, threshold=0))


def test_decode_shard_payload_rejects_boolean_version() -> None:
    with pytest.raises(ValueError, match="shard version must be an int"):
        _decode(FIELDS | {"version": True})


def test_shard_count_limit_applies_to_splitting_and_decoding(keys) -> None:
    with pytest.raises(ValueError):
        _split(keys, total=MAX_SHARES + 1)
    with pytest.raises(ValueError, match="share_count"):
        _decode(FIELDS | {"share_count": MAX_SHARES + 1})


def test_decode_rejects_invalid_share_length_shapes(subtests) -> None:
    for name, length, share_size in (
        ("share-not-block-multiple", 1, 15),
        ("length-exceeds-share", 17, 16),
        ("share-length-inconsistent-with-length", 1, 32),
    ):
        with subtests.test(name), pytest.raises(ValueError):
            _decode(FIELDS | {"length": length, "share": b"\x01" * share_size})
