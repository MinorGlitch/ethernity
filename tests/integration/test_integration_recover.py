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

from dataclasses import replace
from pathlib import Path

import pytest
import segno

from ethernity.config.install import DEFAULT_CONFIG_PATH
from ethernity.crypto import encrypt_bytes_with_passphrase, generate_passphrase
from ethernity.crypto.document_identity import (
    doc_hash_from_ciphertext,
    doc_id_and_hash_from_ciphertext,
)
from ethernity.crypto.sharding import split_passphrase
from ethernity.crypto.signing import derive_public_key
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.formats.document_codec import (
    build_manifest_and_payload,
    build_single_file_manifest,
    encode_backup_document,
)
from ethernity.formats.manifest import PAYLOAD_CODEC_GZIP, BackupFile
from ethernity.formats.payload_codec import encode_payload_for_manifest
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared import outputs
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.frame_inputs import frame_from_fallback
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.planning import plan_from_request
from ethernity.jobs.shared.recovery.service import execute_recover_plan
from ethernity.render.fallback_text import format_zbase32_lines
from tests.support import backups
from tests.support.backups import auth_frame, encrypt_quickly, frame, shard_frame, write_codes
from tests.support.commands import run_command

TEST_SIGNING_SEED = b"\x11" * 32


def _single_file(payload: bytes, name: str = "payload.bin") -> bytes:
    manifest = build_single_file_manifest(name, payload, signing_seed=TEST_SIGNING_SEED)
    return encode_backup_document(payload, manifest)


def _codes(ciphertext: bytes, size: int) -> list[Frame]:
    return chunk_payload(
        ciphertext,
        doc_id=doc_id_and_hash_from_ciphertext(ciphertext)[0],
        frame_type=FrameType.MAIN_DOCUMENT,
        chunk_size=size,
    )


def _fallback(path: Path, code: Frame) -> Path:
    lines = format_zbase32_lines(
        encode_zbase32(encode_frame(code)), group_size=4, line_length=80, line_count=None
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _recover(output: Path, inputs: RecoveryInputs, *, unsigned: bool = False) -> None:
    plan = plan_from_request(
        inputs, allow_unsigned=unsigned, output_path=output, config_path=DEFAULT_CONFIG_PATH
    )
    execute_recover_plan(plan)


def test_recover_from_payloads_file(tmp_path: Path) -> None:
    payload = b"hello integration"
    ciphertext, phrase = encrypt_bytes_with_passphrase(_single_file(payload), passphrase=None)
    codes = write_codes(tmp_path / "frames.txt", _codes(ciphertext, 8))
    output = tmp_path / "out.bin"
    _recover(output, RecoveryInputs(payloads_file=codes, passphrase=phrase), unsigned=True)
    assert output.read_bytes() == payload


def test_recover_from_scan_image(tmp_path: Path) -> None:
    phrase = generate_passphrase()
    payload = b"scan integration"
    page = frame(encrypt_quickly(_single_file(payload), phrase))
    picture = tmp_path / "qr.png"
    code = segno.make(encode_qr_payload(encode_frame(page)), error="Q")
    code.save(str(picture), kind="png", scale=4, border=2)

    output = tmp_path / "out.bin"
    _recover(output, RecoveryInputs(source_paths=[picture], passphrase=phrase), unsigned=True)
    assert output.read_bytes() == payload


def test_recover_multi_file_output_dir(tmp_path: Path) -> None:
    files = [
        BackupFile(path="alpha.txt", data=b"alpha", mtime=1),
        BackupFile(path="beta/beta.txt", data=b"beta", mtime=2),
    ]
    manifest, payload = build_manifest_and_payload(
        files, sealed=False, created_at=0.0, signing_seed=TEST_SIGNING_SEED
    )
    phrase = generate_passphrase()
    page = frame(encrypt_quickly(encode_backup_document(payload, manifest), phrase))
    source = _fallback(tmp_path / "fallback.txt", page)
    output = tmp_path / "out"
    _recover(output, RecoveryInputs(recovery_text_file=source, passphrase=phrase), unsigned=True)
    assert {
        p.relative_to(output).as_posix(): p.read_bytes() for p in output.rglob("*") if p.is_file()
    } == {"alpha.txt": b"alpha", "beta/beta.txt": b"beta"}


def test_recover_rejects_gzip_payload_with_trailing_bytes(tmp_path: Path) -> None:
    payload = b"gzip trailing integration" * 32
    manifest = build_single_file_manifest("payload.bin", payload, signing_seed=TEST_SIGNING_SEED)
    encoded, codec = encode_payload_for_manifest(payload, mode=PAYLOAD_CODEC_GZIP)
    document = encode_backup_document(encoded + b"junk", replace(manifest, payload_codec=codec))
    phrase = generate_passphrase()
    codes = write_codes(tmp_path / "frames.txt", _codes(encrypt_quickly(document, phrase), 64))
    output = tmp_path / "out.bin"
    with pytest.raises(ValueError, match="trailing data"):
        _recover(output, RecoveryInputs(payloads_file=codes, passphrase=phrase), unsigned=True)
    assert not output.exists()


def test_restore_creates_a_folder_for_a_single_file_backup(tmp_path: Path) -> None:
    payload = b"restore folder semantics"
    phrase = "restore test phrase"
    ciphertext = encrypt_quickly(_single_file(payload, "note.txt"), phrase)
    signature = auth_frame(doc_hash_from_ciphertext(ciphertext), signing_seed=TEST_SIGNING_SEED)
    source = write_codes(tmp_path / "payloads.txt", [*_codes(ciphertext, 500), signature])
    destination = tmp_path / "recovered"
    request = RestoreRequest(
        inputs=RecoveryInputs(payloads_file=source, passphrase="incorrect test phrase"),
        output_path=destination,
    )
    assert not request.issues()
    with pytest.raises(ValueError, match="decryption failed"):
        restore(request)
    assert not destination.exists()

    request.inputs.passphrase = phrase
    result = restore(request)
    assert result.trust_basis == "internally_consistent"
    assert result.files == (("note.txt", len(payload)),)
    assert payload not in repr(result).encode()
    assert result.output_paths == (destination / "note.txt",)
    assert (destination / "note.txt").read_bytes() == payload

    (destination / "note.txt").write_bytes(b"edited")
    with pytest.raises(JobValidationError) as failure:
        restore(request)
    assert failure.value.code == "RESTORE_DESTINATION_INVALID"
    assert (destination / "note.txt").read_bytes() == b"edited"


@pytest.mark.portability
def test_restore_warns_when_the_previous_folder_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_codes(tmp_path / "source.txt", backups.small_backup().signed)
    destination = tmp_path / "restored"
    destination.mkdir()
    monkeypatch.setattr(outputs, "_is_posix", lambda: False)
    remove = Path.rmdir

    def keep_previous(path: Path) -> None:
        if path.parent == tmp_path and path.name.startswith(".restore-"):
            raise PermissionError("folder busy")
        remove(path)

    monkeypatch.setattr(Path, "rmdir", keep_previous)
    result = run_command(
        [
            "--quiet",
            "restore",
            "--payloads-file",
            source,
            "--passphrase",
            backups.PASSPHRASE,
            "--output",
            destination,
            "--yes",
        ]
    )

    [previous] = tmp_path.glob(".restore-*")
    assert "Files restored." in result.stdout
    assert "Could not remove the previous folder" in result.stderr
    assert str(previous) in result.stderr
    for name, data in backups.FILES.items():
        assert (destination / name).read_bytes() == data


@pytest.mark.parametrize("as_text", [False, True], ids=["extra-shard-codes", "quorum-from-text"])
def test_recover_from_sheets(tmp_path: Path, as_text: bool) -> None:
    phrase = generate_passphrase()
    payload = b"shard recovery"
    ciphertext = encrypt_quickly(_single_file(payload), phrase)
    digest = doc_hash_from_ciphertext(ciphertext)
    signature = auth_frame(digest, signing_seed=TEST_SIGNING_SEED)
    codes = write_codes(
        tmp_path / "frames.txt", [*_codes(ciphertext, 10 if as_text else 12), signature]
    )
    shares = split_passphrase(
        phrase,
        threshold=2,
        shares=3,
        doc_hash=digest,
        sign_priv=TEST_SIGNING_SEED,
        sign_pub=derive_public_key(TEST_SIGNING_SEED),
    )
    sheets = [shard_frame(share) for share in shares]
    if as_text:
        sheets = [
            frame_from_fallback(str(_fallback(tmp_path / f"shard_{n}.txt", sheet)))
            for n, sheet in enumerate(sheets[:2], 1)
        ]
    recovery = write_codes(tmp_path / "shards.txt", sheets)
    output = tmp_path / "recovered.bin"
    _recover(output, RecoveryInputs(payloads_file=codes, recovery_payload_files=[recovery]))
    assert output.read_bytes() == payload
