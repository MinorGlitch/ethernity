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

from dataclasses import replace
from unittest import mock

import pytest

from ethernity.crypto.sharding import (
    LEGACY_SHARD_VERSION,
    SHARD_VERSION,
    ShardPayload,
    decode_shard_payload,
)
from ethernity.crypto.signing import SHARD_SET_ID_LEN
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType, decode_frame, encode_frame
from ethernity.jobs.shared.recovery import keys
from tests.support.backups import PASSPHRASE, frame, shard_frame, small_backup

_DOC_ID = b"d" * DOC_ID_LEN
_FIRST = ShardPayload(
    share_index=1,
    threshold=2,
    share_count=3,
    key_type="passphrase",
    share=b"A" * 16,
    secret_len=16,
    doc_hash=b"h" * 32,
    sign_pub=b"p" * 32,
    signature=b"s" * 64,
    shard_set_id=b"s" * SHARD_SET_ID_LEN,
)
_SECOND = replace(_FIRST, share_index=2, share=b"B" * 16)


@pytest.mark.parametrize(
    ("frames", "expected_id", "reason"),
    [
        ([], None, "no shard payloads"),
        ([frame()], None, "KEY_DOCUMENT"),
        ([frame(b"shard", frame_type=FrameType.KEY_DOCUMENT)], _DOC_ID, "doc_id does not match"),
        (
            [frame(b"shard", frame_type=FrameType.KEY_DOCUMENT, doc_id=_DOC_ID, index=1, total=2)],
            _DOC_ID,
            "single-frame",
        ),
    ],
    ids=["empty", "wrong-type", "wrong-document", "multiframe"],
)
def test_invalid_shard_frames_are_rejected_before_decoding(
    frames: list[Frame], expected_id: bytes | None, reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        keys.passphrase_from_shard_frames(
            frames,
            expected_doc_id=expected_id,
            expected_doc_hash=None,
            expected_sign_pub=None,
            allow_unsigned=True,
        )


@pytest.mark.parametrize(
    ("other", "reason"),
    [
        (replace(_SECOND, doc_hash=b"x" * 32), "doc_hash does not match"),
        (replace(_SECOND, sign_pub=b"q" * 32), "signing key does not match"),
        (replace(_FIRST, share=b"B" * 16), "duplicate shard index with mismatched data"),
        (replace(_FIRST, signature=b"t" * 64), "duplicate shard index with mismatched data"),
        (replace(_SECOND, threshold=3), "thresholds do not match"),
        (replace(_SECOND, share_count=4), "share counts do not match"),
        (None, "need at least 2 shard"),
    ],
    ids=["hash", "signer", "duplicate-data", "duplicate-signature", "threshold", "count", "short"],
)
def test_unsigned_recovery_still_requires_a_consistent_quorum(
    other: ShardPayload | None, reason: str
) -> None:
    frames = [shard_frame(_FIRST, doc_id=_DOC_ID)]
    if other is not None:
        frames.append(shard_frame(other, doc_id=_DOC_ID))
    with pytest.raises(ValueError, match=reason):
        keys.passphrase_from_shard_frames(
            frames,
            expected_doc_id=_DOC_ID,
            expected_doc_hash=None,
            expected_sign_pub=None,
            allow_unsigned=True,
        )


def test_rejects_invalid_shard_signature_in_strict_mode() -> None:
    backup = small_backup()
    with pytest.raises(ValueError, match="invalid shard signature"):
        keys.passphrase_from_shard_frames(
            [backup.changed_sheet()],
            expected_doc_id=backup.original.signature.doc_id,
            expected_doc_hash=None,
            expected_sign_pub=None,
            allow_unsigned=False,
        )


@pytest.mark.parametrize(
    "legacy, order",
    [(True, (0, 2)), (True, (0, 2, 1)), (False, (1, 2))],
    ids=["legacy-threshold", "legacy-extra", "current-threshold"],
)
def test_signed_shards_recover_the_passphrase(legacy: bool, order: tuple[int, ...]) -> None:
    backup = small_backup()
    original = backup.sheets(legacy=legacy)
    sheets = [decode_frame(encode_frame(sheet)) for sheet in original]
    assert tuple(sheets) == original
    shards = [decode_shard_payload(sheet.data) for sheet in sheets]
    assert [shard.share_index for shard in shards] == [1, 2, 3]
    assert {shard.version for shard in shards} == {
        LEGACY_SHARD_VERSION if legacy else SHARD_VERSION
    }
    assert len({shard.shard_set_id for shard in shards}) == 1
    assert (shards[0].shard_set_id is None) == legacy
    recovered = keys.passphrase_from_shard_frames(
        [sheets[index] for index in order],
        expected_doc_id=backup.original.signature.doc_id,
        expected_doc_hash=backup.original.doc_hash,
        expected_sign_pub=backup.original.signer,
        allow_unsigned=False,
    )
    assert recovered == PASSPHRASE


def test_rejects_v2_shards_with_mismatched_set_ids_at_threshold() -> None:
    backup = small_backup()
    first = backup.sheets(total=4)
    second = backup.sheets(total=4)
    with pytest.raises(ValueError, match="not mutually compatible"):
        keys.passphrase_from_shard_frames(
            [first[0], second[1]],
            expected_doc_id=backup.original.signature.doc_id,
            expected_doc_hash=backup.original.doc_hash,
            expected_sign_pub=backup.original.signer,
            allow_unsigned=False,
        )


def test_recovers_passphrase_and_dedupes_identical_duplicate() -> None:
    frames = [shard_frame(sheet, doc_id=_DOC_ID) for sheet in (_FIRST, _FIRST, _SECOND)]
    with mock.patch.object(keys, "recover_passphrase", return_value="ok") as recover:
        result = keys.passphrase_from_shard_frames(
            frames,
            expected_doc_id=_DOC_ID,
            expected_doc_hash=None,
            expected_sign_pub=None,
            allow_unsigned=True,
        )
    assert result == "ok"
    recover.assert_called_once()
    assert recover.call_args.args[0] == [_FIRST, _SECOND]


def test_rejects_passphrase_shards_for_signing_seed_recovery() -> None:
    payload = replace(_FIRST, threshold=1, share_count=1)
    with pytest.raises(ValueError, match="signing key shards"):
        keys.signing_seed_from_shard_frames(
            [shard_frame(payload, doc_id=_DOC_ID)],
            expected_doc_id=_DOC_ID,
            expected_doc_hash=None,
            expected_sign_pub=None,
            allow_unsigned=False,
        )
