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
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import FrameType, decode_frame
from ethernity.encoding.qr_payloads import (
    QR_PAYLOAD_CODEC_BASE64,
    decode_qr_payload,
    encode_qr_payload,
)
from ethernity.formats.document_codec import decode_backup_document
from ethernity.qr.scan import scan_qr_payloads
from tests.e2e._cli import run_task
from tests.e2e._frozen_files import profile_config_path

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
    tmp_path: Path, scenario: str, profile: str
) -> None:
    source = tmp_path / "source"
    shutil.copytree(_FIXTURE_SOURCE, source)
    config = DEFAULT_CONFIG_PATH
    if scenario == "file_no_shard":
        config = profile_config_path(tmp_path, profile)
        inputs = ("--input", source / "standalone_secret.txt")
        expected = ["standalone_secret.txt"]
    elif scenario in {"directory_no_shard", "sharded_embedded"}:
        source = source / "directory_payload"
        inputs = ("--input-dir", source)
        expected = _DIRECTORY_EXPECTED
    else:
        inputs = (
            "--input",
            source / "mixed_input.txt",
            "--input-dir",
            source / "directory_payload",
            "--base-dir",
            source,
        )
        expected = _MIXED_EXPECTED

    sharded = scenario in {"sharded_embedded", "sharded_signing_sharded"}
    signing_shards = scenario == "sharded_signing_sharded"
    options = ["--recovery-count", "0"]
    if sharded:
        options = [
            "--recovery-threshold",
            "2",
            "--recovery-count",
            "3",
            "--signing-key-mode",
            "sharded" if signing_shards else "embedded",
        ]
        if signing_shards:
            options.extend(["--signing-key-threshold", "1", "--signing-key-count", "2"])

    output = tmp_path / "backup"
    run_task(
        tmp_path,
        "backup",
        *inputs,
        "--output-dir",
        output,
        "--passphrase",
        _TEST_PASSPHRASE,
        *options,
        "--design",
        "forge",
        config=config,
    )
    [backup] = output.glob("backup-*")
    for name in ("qr_document.pdf", "recovery_document.pdf", "recovery_kit_index.pdf"):
        assert (backup / name).stat().st_size > 0, name
    shards = sorted(backup.glob("shard-*.pdf"))
    signing = sorted(backup.glob("signing-key-shard-*.pdf"))
    assert len(shards) == (3 if sharded else 0)
    assert len(signing) == (2 if signing_shards else 0)
    _assert_manifest_matches_frozen(backup, profile=profile, scenario_id=scenario)
    if signing:
        _check_signing_pages(signing)

    restored = tmp_path / "restored"
    run_task(
        tmp_path,
        "restore",
        "--scan",
        backup / "qr_document.pdf",
        *_unlock_args(tmp_path, shards),
        "--output",
        restored,
        config=config,
    )
    if scenario == "file_no_shard":
        assert sorted(path.name for path in restored.iterdir()) == expected
    assert {
        path.relative_to(restored).as_posix(): path.read_bytes()
        for path in restored.rglob("*")
        if path.is_file()
    } == {name: (source / name).read_bytes() for name in expected}


def _unlock_args(tmp_path: Path, shards: list[Path]) -> tuple[str, str]:
    if not shards:
        return "--passphrase", _TEST_PASSPHRASE
    payloads = scan_qr_payloads([str(path) for path in shards[:2]])
    assert payloads
    codes = tmp_path / "shard_payloads.txt"
    lines = []
    for payload in payloads:
        if isinstance(payload, bytes):
            payload = encode_qr_payload(payload, codec=QR_PAYLOAD_CODEC_BASE64)
        assert isinstance(payload, str)
        lines.append(payload)
    codes.write_text("\n".join(lines), encoding="utf-8")
    return "--recovery-payloads-file", str(codes)


def _check_signing_pages(paths: list[Path]) -> None:
    decoded = []
    for payload in scan_qr_payloads([str(path) for path in paths]):
        if isinstance(payload, bytes):
            try:
                decoded.append(decode_frame(payload))
                continue
            except ValueError:
                pass
        try:
            decoded.append(decode_frame(decode_qr_payload(payload)))
        except ValueError:
            continue
    assert decoded
    assert all(frame.frame_type == FrameType.KEY_DOCUMENT for frame in decoded)


def _assert_manifest_matches_frozen(
    output_dir: Path,
    *,
    profile: str,
    scenario_id: str,
) -> None:
    payloads = scan_qr_payloads([str(output_dir / "qr_document.pdf")])
    frames = []
    for payload in payloads:
        try:
            frame = (
                decode_frame(decode_qr_payload(payload))
                if profile == "base64"
                else decode_frame(payload)
            )
        except ValueError:
            continue
        if frame.frame_type == FrameType.MAIN_DOCUMENT:
            frames.append(frame)
    ciphertext = reassemble_payload(frames, expected_frame_type=FrameType.MAIN_DOCUMENT)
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
