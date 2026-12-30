"""The builders of codes and plans make valid ones when a test asks for nothing special."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import LEGACY_SHARD_VERSION, decode_shard_payload, split_passphrase
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import (
    DOC_ID_LEN,
    VERSION,
    Frame,
    FrameType,
    decode_frame,
    encode_frame,
)
from ethernity.jobs.shared.recovery.keys import passphrase_from_shard_frames
from ethernity.jobs.shared.recovery.planning import inspect_from_request
from ethernity.jobs.shared.recovery.service import execute_recover_plan
from ethernity.jobs.shared.requests import RecoveryRequest
from tests.support.backups import (
    FILES,
    PASSPHRASE,
    SIGNING_SEED,
    auth_frame,
    frame,
    recovery_plan,
    shard_frame,
    small_backup,
)

ANOTHER = b"\x42" * DOC_ID_LEN


def test_a_frame_holds_a_whole_document_with_its_own_identifier() -> None:
    made = frame()

    assert decode_frame(encode_frame(made)) == made
    assert made.doc_id == doc_id_and_hash_from_ciphertext(made.data)[0]
    assert reassemble_payload([made]) == made.data


def test_a_frame_has_the_values_that_it_is_given() -> None:
    made = frame(b"part", frame_type=FrameType.KEY_DOCUMENT, doc_id=ANOTHER, index=2, total=5)

    assert made == Frame(VERSION, FrameType.KEY_DOCUMENT, ANOTHER, 2, 5, b"part")


@pytest.mark.parametrize("data", [None, b"another document"], ids=["usual", "another"])
def test_an_auth_frame_signs_the_document(data: bytes | None) -> None:
    document = frame() if data is None else frame(data)
    signature = auth_frame(
        None if data is None else doc_id_and_hash_from_ciphertext(document.data)[1]
    )

    found = inspect_from_request(RecoveryRequest(frames=[document, signature]))

    assert decode_frame(encode_frame(signature)) == signature
    assert found.auth_status == "verified"
    assert found.auth_payload is not None
    assert found.auth_payload.sign_pub == derive_public_key(SIGNING_SEED)


def test_an_auth_frame_can_lie_beside_another_document() -> None:
    assert auth_frame(doc_id=ANOTHER).doc_id == ANOTHER
    assert auth_frame(doc_id=b"").doc_id == b""
    assert auth_frame(doc_id=ANOTHER).data == auth_frame().data
    assert auth_frame(signing_seed=b"o" * 32).data != auth_frame().data


def test_shard_frames_belong_to_the_document_that_the_shards_name() -> None:
    original = small_backup().original
    shards = split_passphrase(
        PASSPHRASE,
        threshold=2,
        shares=3,
        doc_hash=original.doc_hash,
        sign_priv=SIGNING_SEED,
        sign_pub=original.signer,
    )
    frames = [shard_frame(shard) for shard in shards]

    assert [decode_frame(encode_frame(made)) for made in frames] == frames
    assert shard_frame(shards[0], doc_id=ANOTHER).doc_id == ANOTHER
    assert shard_frame(shards[0], doc_id=b"").doc_id == b""
    opened = passphrase_from_shard_frames(
        frames[1:],
        expected_doc_id=original.pages[0].doc_id,
        expected_doc_hash=original.doc_hash,
        expected_sign_pub=original.signer,
        allow_unsigned=False,
    )
    assert opened == PASSPHRASE


def test_legacy_shards_of_a_small_backup_open_it() -> None:
    original = small_backup().original
    frames = small_backup().sheets(legacy=True)
    shards = [decode_shard_payload(made.data) for made in frames]

    assert [shard.share_index for shard in shards] == [1, 2, 3]
    assert {(shard.version, shard.shard_set_id) for shard in shards} == {
        (LEGACY_SHARD_VERSION, None)
    }
    opened = passphrase_from_shard_frames(
        list(frames[:2]),
        expected_doc_id=original.pages[0].doc_id,
        expected_doc_hash=original.doc_hash,
        expected_sign_pub=original.signer,
        allow_unsigned=False,
    )
    assert opened == PASSPHRASE


def test_a_recovery_plan_restores_a_small_backup(tmp_path: Path) -> None:
    folder = tmp_path / "restored"
    latest = small_backup().original.fingerprint
    result = execute_recover_plan(
        recovery_plan(output_path=str(folder), expected_head_doc_hash=latest)
    )

    assert {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    } == FILES
    assert set(result.output_paths) == {folder / name for name in FILES}
    assert dict(result.files) == {name: len(data) for name, data in FILES.items()}
    assert result.signing_key_verified


def test_a_recovery_plan_has_the_values_that_it_is_given() -> None:
    plan = recovery_plan(b"locked", passphrase="other", signing_seed=b"o" * 32, extension_index=1)

    assert (plan.doc_id, plan.doc_hash) == doc_id_and_hash_from_ciphertext(b"locked")
    assert plan.passphrase == "other"
    assert plan.auth_payload is not None
    assert plan.auth_payload.sign_pub == derive_public_key(b"o" * 32)
    assert plan.extension_index == 1
    with pytest.raises(TypeError):
        recovery_plan(made_up=1)
