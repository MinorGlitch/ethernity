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

import json
import shutil
from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import decrypt_bytes
from ethernity.crypto.document_identity import doc_hash_from_ciphertext, doc_id_from_doc_hash
from ethernity.crypto.sharding import decode_shard_payload, recover_signing_seed
from ethernity.crypto.signing import AuthPayload, decode_auth_payload, derive_public_key
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import Frame, FrameType, decode_frame
from ethernity.encoding.qr_payloads import QrPayloadCodec, decode_qr_payload
from ethernity.formats.document_codec import decode_backup_document
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.qr.scan import scan_qr_payloads
from tests.e2e._frozen_files import profile_config_path, restore_files
from tests.support.backups import write_codes

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_SOURCE = _REPO_ROOT / "tests" / "fixtures" / "v1_0" / "source"
_FROZEN_ROOT = _REPO_ROOT / "tests" / "fixtures" / "v1_0" / "golden"
_TEST_PASSPHRASE = "stable-v1-baseline-passphrase"

_DIRECTORY_EXPECTED = [
    "alpha.txt",
    "nested/beta.json",
    "nested/raw.bin",
]
_MIXED_EXPECTED = [
    "mixed_input.txt",
    "directory_payload/alpha.txt",
    "directory_payload/nested/beta.json",
    "directory_payload/nested/raw.bin",
]


@pytest.mark.parametrize(
    ("scenario", "profile"),
    [
        ("file_no_shard", "raw"),
        ("file_no_shard", "base64"),
        ("directory_no_shard", "raw"),
        ("mixed_no_shard", "raw"),
        ("sharded_embedded", "raw"),
        ("sharded_signing_sharded", "raw"),
    ],
)
def test_current_backup_matches_frozen_manifest_and_restores(
    tmp_path: Path, scenario: str, profile: QrPayloadCodec
) -> None:
    source = tmp_path / "source"
    shutil.copytree(_FIXTURE_SOURCE, source)
    config = DEFAULT_CONFIG_PATH
    files, directories = [], []
    base_dir = None
    if scenario == "file_no_shard":
        config = profile_config_path(tmp_path, profile)
        files = [source / "standalone_secret.txt"]
        expected = ["standalone_secret.txt"]
    elif scenario in {"directory_no_shard", "sharded_embedded"}:
        source = source / "directory_payload"
        directories = [source]
        expected = _DIRECTORY_EXPECTED
    else:
        files = [source / "mixed_input.txt"]
        directories = [source / "directory_payload"]
        base_dir = source
        expected = _MIXED_EXPECTED

    sharded = scenario in {"sharded_embedded", "sharded_signing_sharded"}
    signing_shards = scenario == "sharded_signing_sharded"
    output = tmp_path / "backup"
    create_backup(
        BackupRequest(
            input_paths=files,
            input_dirs=directories,
            base_dir=base_dir,
            config_path=config,
            output_dir=output,
            passphrase=_TEST_PASSPHRASE,
            recovery_method="custom_shards" if sharded else "single_phrase",
            shard_threshold=2,
            shard_count=3 if sharded else 0,
            signing_key_mode="sharded" if signing_shards else "embedded",
            signing_key_shard_threshold=1 if signing_shards else None,
            signing_key_shard_count=2 if signing_shards else None,
            design="forge",
        )
    )
    [backup] = output.glob("backup-*")
    for name in ("qr_document.pdf", "recovery_document.pdf", "recovery_kit_index.pdf"):
        assert (backup / name).stat().st_size > 0, name
    shards = sorted(backup.glob("shard-*.pdf"))
    signing = sorted(backup.glob("signing-key-shard-*.pdf"))
    assert len(shards) == (3 if sharded else 0)
    assert len(signing) == (2 if signing_shards else 0)
    frames = _check_backup(backup, signing, profile=profile, scenario_id=scenario)

    # Reuse the printed codes we just scanned. Sharded backups must unlock from the PDFs alone.
    inputs = RecoveryInputs(
        payloads_file=write_codes(tmp_path / "main.txt", frames),
        recovery_documents=shards[:2],
        passphrase=None if sharded else _TEST_PASSPHRASE,
    )
    restored = tmp_path / "restored"
    restore_files(inputs, restored, config)
    if scenario == "file_no_shard":
        assert sorted(path.name for path in restored.iterdir()) == expected
    assert {
        path.relative_to(restored).as_posix(): path.read_bytes()
        for path in restored.rglob("*")
        if path.is_file()
    } == {name: (source / name).read_bytes() for name in expected}


def _check_signing_pages(paths: list[Path], auth: AuthPayload, profile: QrPayloadCodec) -> None:
    # Either printed sheet must recover the signing key of this exact backup.
    for index, path in enumerate(paths, 1):
        [payload] = scan_qr_payloads([path])
        frame = decode_frame(decode_qr_payload(payload, codec=profile))
        assert frame.frame_type == FrameType.KEY_DOCUMENT
        assert frame.doc_id == doc_id_from_doc_hash(auth.doc_hash)
        shard = decode_shard_payload(frame.data)
        assert (shard.key_type, shard.share_index, shard.threshold, shard.share_count) == (
            "signing-seed",
            index,
            1,
            2,
        )
        assert (shard.doc_hash, shard.sign_pub) == (auth.doc_hash, auth.sign_pub)
        assert derive_public_key(recover_signing_seed([shard])) == auth.sign_pub


def _check_backup(
    output_dir: Path,
    signing: list[Path],
    *,
    profile: QrPayloadCodec,
    scenario_id: str,
) -> list[Frame]:
    payloads = scan_qr_payloads([output_dir / "qr_document.pdf"])
    frames = [decode_frame(decode_qr_payload(p, codec=profile)) for p in payloads]
    ciphertext = reassemble_payload([f for f in frames if f.frame_type == FrameType.MAIN_DOCUMENT])
    [auth] = [decode_auth_payload(f.data) for f in frames if f.frame_type == FrameType.AUTH]
    assert auth.doc_hash == doc_hash_from_ciphertext(ciphertext)
    if signing:
        _check_signing_pages(signing, auth, profile)

    plaintext = decrypt_bytes(ciphertext, passphrase=_TEST_PASSPHRASE)
    assert plaintext[:4] == b"AY\x02\x01"
    manifest, _payload = decode_backup_document(plaintext)
    files = sorted(
        (
            {
                "path": entry.path,
                "size": entry.size,
                "sha256": entry.sha256.hex(),
            }
            for entry in manifest.files
        ),
        key=lambda item: item["path"],
    )
    details = {
        "sealed": manifest.sealed,
        "input_origin": manifest.input_origin,
        "input_roots": list(manifest.input_roots),
        "files": files,
    }
    snapshot_path = _FROZEN_ROOT / profile / scenario_id / "snapshot.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    legacy_projection = dict(snapshot["manifest_projection"])
    assert legacy_projection.pop("version") == 1
    assert details == legacy_projection
    return frames
