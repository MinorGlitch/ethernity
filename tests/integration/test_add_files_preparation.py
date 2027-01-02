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
from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import decrypt_bytes
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.signing import (
    decode_auth_payload,
    encode_auth_payload,
)
from ethernity.encoding.chunking import chunk_payload, reassemble_payload
from ethernity.encoding.framing import Frame, FrameType
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    decode_backup_document,
    encode_backup_document,
)
from ethernity.formats.extension_mode import UpdateMode
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.planning import open_update_source
from ethernity.jobs.add_files.prepare import prepare_add_files_run
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_payloads
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support import backups

# These tests open the same few frozen backups again and again.
pytestmark = pytest.mark.usefixtures("remember_decryption")

FIXTURE_ROOT = Path(__file__).parents[1] / "fixtures" / "v1_2" / "extension_golden"
GZIP_CHAIN = FIXTURE_ROOT / "base64" / "gzip_replacement_chain"
RAW_CHAIN = FIXTURE_ROOT / "raw" / "large_raw_two_extension_chain"
PASSPHRASE = "stable-v1_2-extension-passphrase"


def _frames(root: Path = GZIP_CHAIN, name: str = "chain") -> tuple[Frame, ...]:
    return tuple(frames_from_payloads(str(root / f"{name}_payloads.txt")))


def _ciphertext(frames: tuple[Frame, ...]) -> bytes:
    return reassemble_payload(
        tuple(frame for frame in frames if frame.frame_type == FrameType.MAIN_DOCUMENT)
    )


def _hash(frames: tuple[Frame, ...]) -> str:
    return doc_id_and_hash_from_ciphertext(_ciphertext(frames))[1].hex()


def _request(**kwargs) -> AddFilesRequest:
    values = {
        "config_path": DEFAULT_CONFIG_PATH,
        "payloads_file": GZIP_CHAIN / "chain_payloads.txt",
        "passphrase": PASSPHRASE,
        "allow_stale_head": True,
    }
    values.update(kwargs)
    inputs = RecoveryInputs(
        **{k: values.pop(k) for k in RecoveryInputs.model_fields if k in values}
    )
    return AddFilesRequest(inputs=inputs, **values)


def _signed_frames(plaintext: bytes, signing_seed: bytes) -> tuple[Frame, ...]:
    ciphertext = backups.encrypt_quickly(plaintext, PASSPHRASE)
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    return (
        *chunk_payload(ciphertext, doc_id=doc_id, frame_type=FrameType.MAIN_DOCUMENT),
        backups.auth_frame(doc_hash, signing_seed=signing_seed),
    )


def test_preparation_requires_recovery_inputs() -> None:
    with pytest.raises(AddFilesError) as exc_info:
        open_update_source(_request(payloads_file=None))
    assert exc_info.value.code == issue_codes.INPUT_REQUIRED


def test_existing_series_rejects_mode_change_before_publication() -> None:
    with pytest.raises(AddFilesError, match="mode is fixed") as caught:
        open_update_source(_request(update_mode=UpdateMode.INCREMENTAL))
    assert caught.value.code == issue_codes.CHAIN_INVALID
    assert open_update_source(_request()).chain.update_mode == UpdateMode.CUMULATIVE


def test_shuffled_duplicate_frames_resolve_the_authenticated_chain(tmp_path: Path) -> None:
    root_frames = _frames(name="root")
    extension_frames = _frames(name="extension_01")
    supplied = reversed((*extension_frames, *root_frames, *extension_frames))

    resolved = open_update_source(
        _request(payloads_file=backups.write_codes(tmp_path / "shuffled.txt", supplied))
    )

    chain = resolved.chain
    assert chain.root_doc_hash.hex() == _hash(root_frames)
    assert chain.head_index == 1
    assert chain.head_doc_hash.hex() == _hash(extension_frames)
    assert len(chain.links) == 1
    assert chain.links[0].auth_status == "verified"
    assert chain.links[0].root_signing_key_verified is True
    assert resolved.document_count == 2
    assert {item.path for item in chain.files} == {
        "alpha.txt",
        "empty-at-root.txt",
        "nested/inherited.txt",
        "new-empty.txt",
    }


def test_pasted_root_and_exported_update_match_an_export_of_the_whole_chain(tmp_path: Path) -> None:
    backup = backups.small_backup(updates=1)
    whole = backups.write_codes(tmp_path / "chain.txt", backup.signed)
    update = backups.write_codes(tmp_path / "update.txt", backup.updates[0].signed)
    exported = open_update_source(_request(payloads_file=whole, passphrase=backups.PASSPHRASE))
    mixed = open_update_source(
        _request(
            recovery_text=backup.original.text,
            payloads_file=update,
            passphrase=backups.PASSPHRASE,
        )
    )

    assert mixed.chain == exported.chain
    assert mixed.passphrase == exported.passphrase


def test_extra_auth_frames_are_matched_by_document_identity(tmp_path: Path) -> None:
    frames = _frames()
    main_frames = tuple(frame for frame in frames if frame.frame_type == FrameType.MAIN_DOCUMENT)
    auth_frames = tuple(frame for frame in frames if frame.frame_type == FrameType.AUTH)

    resolved = open_update_source(
        _request(
            payloads_file=backups.write_codes(tmp_path / "pages.txt", reversed(main_frames)),
            auth_payloads_file=backups.write_codes(tmp_path / "auth.txt", reversed(auth_frames)),
        )
    )

    assert resolved.chain.head_doc_hash.hex() == _hash(_frames(name="extension_01"))


@pytest.mark.parametrize("name", ["root", "chain"])
def test_source_freshness_requires_a_pin_or_explicit_acknowledgement(name: str) -> None:
    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(payloads_file=GZIP_CHAIN / f"{name}_payloads.txt", allow_stale_head=False)
        )
    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED


def test_expected_head_pin_is_normalized_and_enforced() -> None:
    head_hash = _hash(_frames(name="extension_01"))
    pinned = open_update_source(
        _request(expected_head_doc_hash=f"  {head_hash.upper()}  ", allow_stale_head=False)
    )
    with pytest.raises(AddFilesError) as caught:
        open_update_source(_request(expected_head_doc_hash="00" * 32))

    assert pinned.chain.head_doc_hash.hex() == head_hash
    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED


def test_missing_ancestor_cannot_be_used_as_an_append_source(tmp_path: Path) -> None:
    history = backups.small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    frames = (*history.original.signed, *history.updates[1].signed)

    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(
                payloads_file=backups.write_codes(tmp_path / "codes.txt", frames),
                passphrase=backups.PASSPHRASE,
            )
        )
    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED


def test_authenticated_forks_cannot_be_used_as_an_append_source(tmp_path: Path) -> None:
    root_manifest, _ = decode_backup_document(
        decrypt_bytes(_ciphertext(_frames(name="root")), passphrase=PASSPHRASE)
    )
    assert root_manifest.signing_seed is not None
    extension_plaintext = decrypt_bytes(
        _ciphertext(_frames(name="extension_01")), passphrase=PASSPHRASE
    )
    fork = _signed_frames(extension_plaintext, root_manifest.signing_seed)

    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(payloads_file=backups.write_codes(tmp_path / "fork.txt", (*_frames(), *fork)))
        )
    assert caught.value.code == issue_codes.RECOVERY_HEAD_UNTRUSTED


@pytest.mark.parametrize("role", ["root", "extension_01"])
def test_invalid_authentication_cannot_be_used_as_an_append_source(
    tmp_path: Path, role: str
) -> None:
    original = _frames()
    codes = backups.write_codes(tmp_path / "codes.txt", original)
    assert open_update_source(_request(payloads_file=codes)).chain.head_index == 1
    doc_id = bytes.fromhex(_hash(_frames(name=role))[:16])
    frames = []
    for frame in original:
        if frame.frame_type == FrameType.AUTH and frame.doc_id == doc_id:
            auth = decode_auth_payload(frame.data)
            signature = bytes([auth.signature[0] ^ 1]) + auth.signature[1:]
            frame = replace(
                frame,
                data=encode_auth_payload(
                    auth.doc_hash, sign_pub=auth.sign_pub, signature=signature
                ),
            )
        frames.append(frame)

    with pytest.raises(AddFilesError, match="invalid auth signature") as caught:
        open_update_source(
            _request(payloads_file=backups.write_codes(tmp_path / "tampered.txt", frames))
        )
    assert caught.value.code == (
        issue_codes.AUTH_SIGNATURE_INVALID
        if role == "root"
        else issue_codes.RECOVERY_HEAD_UNTRUSTED
    )


def test_sealed_root_cannot_be_used_as_an_append_source(tmp_path: Path) -> None:
    manifest, payload = build_manifest_and_payload(
        (BackupFile("sealed.txt", b"sealed root", 1),), sealed=True, created_at=1.0
    )
    frames = _signed_frames(encode_backup_document(payload, manifest), b"s" * 32)

    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(payloads_file=backups.write_codes(tmp_path / "codes.txt", frames))
        )
    assert caught.value.code == issue_codes.SEALED_ROOT_CANNOT_ACCEPT_UPDATES


def test_embedded_seed_must_match_authenticated_root_signing_key(tmp_path: Path) -> None:
    manifest, payload = build_manifest_and_payload(
        (BackupFile("root.txt", b"unsealed root", 1),),
        signing_seed=b"a" * 32,
        created_at=1.0,
    )
    frames = _signed_frames(encode_backup_document(payload, manifest), b"b" * 32)

    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(payloads_file=backups.write_codes(tmp_path / "codes.txt", frames))
        )
    assert caught.value.code == issue_codes.ROOT_SIGNING_KEY_MISMATCH


def test_root_shards_unlock_a_multi_extension_source_without_a_passphrase() -> None:
    resolved = open_update_source(
        _request(
            payloads_file=RAW_CHAIN / "chain_payloads.txt",
            passphrase=None,
            recovery_payload_files=[RAW_CHAIN / "root_shard_payloads_threshold.txt"],
        )
    )

    assert resolved.chain.head_index == 2
    assert len(resolved.chain.links) == 2
    assert resolved.passphrase == PASSPHRASE


def test_insufficient_root_shards_do_not_produce_append_authority(tmp_path: Path) -> None:
    shards = frames_from_payloads(str(RAW_CHAIN / "root_shard_payloads_threshold.txt"))
    sheet = backups.write_codes(tmp_path / "sheet.txt", shards[:1])
    with pytest.raises(AddFilesError) as caught:
        open_update_source(
            _request(
                payloads_file=RAW_CHAIN / "root_payloads.txt",
                passphrase=None,
                recovery_payload_files=[sheet],
            )
        )
    assert caught.value.code == issue_codes.PASSPHRASE_SHARDS_UNDER_QUORUM


def test_wrong_passphrase_does_not_produce_append_authority(tmp_path: Path) -> None:
    codes = backups.write_codes(tmp_path / "codes.txt", backups.small_backup(updates=1).signed)
    request = _request(payloads_file=codes, passphrase="wrong passphrase")
    with pytest.raises(AddFilesError) as caught:
        open_update_source(request)
    assert caught.value.code == "UNLOCK_FAILED"


@pytest.mark.parametrize(("existing_path", "selected_path"), [("a", "a/b"), ("a/b", "a")])
def test_conflicting_update_paths_require_a_new_backup(
    tmp_path: Path, existing_path: str, selected_path: str
) -> None:
    seed = b"a" * 32
    manifest, payload = build_manifest_and_payload(
        (BackupFile(existing_path, b"root", 1),), signing_seed=seed, created_at=1.0
    )
    selected = tmp_path / selected_path
    selected.parent.mkdir(parents=True, exist_ok=True)
    selected.write_bytes(b"new file")
    frames = _signed_frames(encode_backup_document(payload, manifest), seed)
    request = _request(
        payloads_file=backups.write_codes(tmp_path / "codes.txt", frames),
        input_paths=[selected],
        base_dir=tmp_path,
    )
    with pytest.raises(AddFilesError, match="Create a new backup") as caught:
        prepare_add_files_run(request)
    assert caught.value.code == issue_codes.DELETE_NOT_SUPPORTED
    assert caught.value.details["stage"] == "file_tree"


def test_selected_file_diff_uses_latest_reconstructed_content(tmp_path: Path) -> None:
    backup = backups.small_backup(updates=1, changing=True)
    selected = tmp_path / "notes.txt"
    request = _request(
        input_paths=[selected],
        payloads_file=backups.write_codes(tmp_path / "chain.txt", backup.signed),
        passphrase=backups.PASSPHRASE,
    )
    # Both versions have the same size and timestamp. Only the bytes distinguish them.
    selected.write_bytes(backups.CHANGES[0]["notes.txt"])
    os.utime(selected, (1, 1))
    with pytest.raises(AddFilesError) as unchanged:
        prepare_add_files_run(request)
    assert unchanged.value.code == issue_codes.ADD_FILES_NO_CHANGES

    selected.write_bytes(backups.FILES["notes.txt"])
    os.utime(selected, (1, 1))
    resolved = prepare_add_files_run(request)
    assert resolved.diff.changed_paths == ("notes.txt",)
    assert resolved.diff.new_paths == ()
    assert resolved.source.chain.head_doc_hash == backup.updates[0].doc_hash


def test_directory_scope_omissions_remain_a_domain_error(tmp_path: Path) -> None:
    selected = tmp_path / "selected"
    selected.mkdir()
    (selected / "alpha.txt").write_bytes(b"next alpha")

    with pytest.raises(AddFilesError) as caught:
        prepare_add_files_run(_request(input_dirs=[selected], base_dir=selected))
    assert caught.value.code == issue_codes.DELETE_NOT_SUPPORTED
    assert tuple(caught.value.details["missing_paths"]) == (
        "empty-at-root.txt",
        "nested/inherited.txt",
        "new-empty.txt",
    )


def test_ambiguous_backup_paths_still_require_an_explicit_base_directory(tmp_path: Path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    selected = nested / "inherited.txt"
    selected.write_bytes(b"next inherited")

    with pytest.raises(AddFilesError) as caught:
        prepare_add_files_run(_request(input_paths=[selected]))
    assert caught.value.code == issue_codes.INVALID_INPUT


@pytest.mark.parametrize("existing_chain", [False, True])
def test_chunking_configuration_only_changes_a_new_chain(
    tmp_path: Path, existing_chain: bool
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[defaults.backup]\nqr_payload_codec = "raw"\n\n'
        "[extension.chunking]\ntarget_size = 32768\nmin_size = 8192\nmax_size = 131072\n",
        encoding="utf-8",
    )
    payloads = GZIP_CHAIN / ("chain_payloads.txt" if existing_chain else "root_payloads.txt")

    resolved = open_update_source(_request(config_path=config, payloads_file=payloads))

    profile = resolved.chain.chunking
    assert (profile.target_size, profile.min_size, profile.max_size) == (
        (16 * 1024, 4 * 1024, 64 * 1024) if existing_chain else (32768, 8192, 131072)
    )
