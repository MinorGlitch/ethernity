"""The builders of codes and plans make valid ones when a test asks for nothing special."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import LEGACY_SHARD_VERSION, decode_shard_payload
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import (
    decode_frame,
    encode_frame,
)
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.keys import passphrase_from_shard_frames
from ethernity.jobs.shared.recovery.planning import inspect_from_request
from ethernity.jobs.shared.recovery.service import execute_recover_plan
from tests.support.backups import (
    FILES,
    PASSPHRASE,
    SIGNING_SEED,
    auth_frame,
    frame,
    recovery_plan,
    small_backup,
    write_codes,
)


@pytest.mark.parametrize("data", [None, b"another document"], ids=["usual", "another"])
def test_an_auth_frame_signs_the_document(data: bytes | None, tmp_path: Path) -> None:
    document = frame() if data is None else frame(data)
    signature = auth_frame(
        None if data is None else doc_id_and_hash_from_ciphertext(document.data)[1]
    )

    found = inspect_from_request(
        RecoveryInputs(payloads_file=write_codes(tmp_path / "signed.txt", [document, signature]))
    )

    assert reassemble_payload([document]) == document.data
    assert decode_frame(encode_frame(signature)) == signature
    assert found.auth_status == "verified"
    assert found.auth_payload is not None
    assert found.auth_payload.sign_pub == derive_public_key(SIGNING_SEED)


@pytest.mark.parametrize("legacy", [False, True])
def test_sheets_of_a_small_backup_open_it(legacy: bool) -> None:
    backup = small_backup()
    original = backup.original
    frames = backup.sheets(legacy=legacy)
    assert tuple(decode_frame(encode_frame(made)) for made in frames) == frames
    shards = [decode_shard_payload(made.data) for made in frames]
    assert [shard.share_index for shard in shards] == [1, 2, 3]
    if legacy:
        assert {(shard.version, shard.shard_set_id) for shard in shards} == {
            (LEGACY_SHARD_VERSION, None)
        }
    else:
        assert len({shard.shard_set_id for shard in shards}) == 1
        assert shards[0].shard_set_id is not None
    opened = passphrase_from_shard_frames(
        list(frames[1:]),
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
