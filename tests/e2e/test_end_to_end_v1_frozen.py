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
from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.qr_payloads import QrPayloadCodec
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.qr.scan import scan_qr_payloads
from tests.e2e import _frozen_files as frozen
from tests.e2e._cli import run_task

EXTERNAL = "sharded_signing_sharded"
SHARDED = ("sharded_embedded", EXTERNAL)
SCENARIOS = {
    "v1_0": ("file_no_shard", "directory_no_shard", "mixed_no_shard", *SHARDED),
    "v1_1": SHARDED,
}
# v1.0 snapshots omit the original sheet projections. Pin each document and signer here.
LEGACY_IDENTITIES = {
    ("base64", "sharded_embedded"): (
        "0522006797413275e7c272fdee459c211fc9dcf3468b7485ff2679c4c4c2d1aa",
        "5e2efad0ac28da975da502d1329b1a12998385d61593f372dae4c45622644669",
    ),
    ("base64", "sharded_signing_sharded"): (
        "d7f460c1b2974b4e197c994e6545e4bde6a8148b0092d0910bc1cacf92b426f5",
        "7eb59879df54f2cea369dbe0444eb22fdb79e08f2022209016952d7f10c26aca",
    ),
    ("raw", "sharded_embedded"): (
        "4c285a1cd9ca7aec3fc0c55c7e0856772bd1d6145e4f822fd82a276e75ed928c",
        "14f8c345300fffb58c1a2b753b6d26915da05feea5dedd40cf9e6d5714d98f49",
    ),
    ("raw", "sharded_signing_sharded"): (
        "07b35e02100afefcf40e2bab474a254ca7e8ebb08ce5348152a57ebc7b3545f3",
        "3e5ad6341b7e868b9da75ea3d4ae211244b9c950443e07e9a552290423582716",
    ),
}


@pytest.mark.parametrize("release", SCENARIOS)
@pytest.mark.parametrize("profile", ["raw", "base64"])
def test_profile_index(release: str, profile: str) -> None:
    root = frozen.FIXTURES / release / "golden" / profile
    index = json.loads((root / "index.json").read_bytes())
    assert index["profile"] == index["qr_payload_codec"] == profile
    assert sorted((row["id"], row["path"]) for row in index["scenarios"]) == sorted(
        (name, f"{name}/snapshot.json") for name in SCENARIOS[release]
    )


def _check_sheets(root: Path, release: str, profile: QrPayloadCodec, snapshot: dict) -> None:
    projections = snapshot.get("backup_shard_projections", {})
    labels: dict[bytes, str] = {}
    names = set()
    for prefix, carrier, kind, expected in (
        ("shard", "shard", "passphrase", root.name in SHARDED),
        ("signing-key-shard", "signing_key_shard", "signing-seed", root.name == EXTERNAL),
    ):
        sheets = sorted((root / "backup").glob(f"{prefix}-*.pdf"))
        threshold, count, length = (2, 3, 29) if kind == "passphrase" else (1, 2, 32)
        assert len(sheets) == snapshot[f"expected_{carrier}_pdfs"] == (count if expected else 0)
        names.update(path.name for path in sheets)
        binary = root / f"{carrier}_payloads_threshold.bin"
        text = binary.with_suffix(".txt")
        if not sheets:
            assert not binary.exists() and not text.exists()
            continue

        frames = frozen.frozen_frames(binary, text)
        assert len(frames) == threshold
        for index, frame in enumerate(frames, 1):
            shard = frozen.checked_shard(frame)
            assert shard.key_type == kind and shard.share_index == index
            assert (shard.threshold, shard.share_count) == (threshold, count)
            assert shard.secret_len == length
            if release == "v1_0":
                assert shard.version == 1 and shard.shard_set_id is None
                assert (shard.doc_hash.hex(), shard.sign_pub.hex()) == LEGACY_IDENTITIES[
                    profile, root.name
                ]
            else:
                assert [frozen.sheet_projection(shard, labels)] == projections[
                    sheets[index - 1].name
                ]
        assert [p.name for p in sheets] == [
            f"{prefix}-{frames[0].doc_id.hex()}-{n}-of-{count}.pdf" for n in range(1, count + 1)
        ]
    if release == "v1_1":
        assert names == projections.keys()
        for [record] in projections.values():
            assert record["version"] == 2 and record["set_id"] is not None


@pytest.mark.parametrize("profile", ["raw", "base64"])
@pytest.mark.parametrize(
    "release,scenario", [(release, name) for release, names in SCENARIOS.items() for name in names]
)
def test_frozen_carriers_and_restored_files(
    tmp_path: Path, release: str, profile: QrPayloadCodec, scenario: str
) -> None:
    root = frozen.FIXTURES / release / "golden" / profile / scenario
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    for name, digest in snapshot["file_hashes"].items():
        folder = root if name.endswith((".txt", ".bin")) else root / "backup"
        assert frozen.sha256_file(folder / name) == digest, name
    frozen.frozen_frames(root / "main_payloads.bin", root / "main_payloads.txt")
    _check_sheets(root, release, profile, snapshot)

    index = json.loads((root.parent / "index.json").read_bytes())
    sharded = snapshot["shard_payload_count"]
    inputs = RecoveryInputs(
        payloads_file=root / "main_payloads.txt",
        recovery_payload_files=[root / "shard_payloads_threshold.txt"] if sharded else [],
        passphrase=None if sharded else index["passphrase"],
    )
    output = tmp_path / "restored"
    frozen.restore_files(inputs, output)
    assert frozen.directory_hashes(output) == snapshot["expected_file_sha256"]


@pytest.mark.parametrize("release,profile", [("v1_0", "base64"), ("v1_1", "raw")])
def test_frozen_pdfs_match_carriers_and_restore(
    tmp_path: Path, release: str, profile: QrPayloadCodec
) -> None:
    root = frozen.FIXTURES / release / "golden" / profile / EXTERNAL
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    for prefix, carrier in (("shard", "shard"), ("signing-key-shard", "signing_key_shard")):
        pdf = sorted((root / "backup").glob(f"{prefix}-*.pdf"))[0]
        binary = root / f"{carrier}_payloads_threshold.bin"
        # Both released samples printed raw frames, including v1.0's "base64" folder.
        # New replacement sheets must use the requested codec in either folder.
        assert scan_qr_payloads([pdf]) == [frozen.read_binary_payload_file(binary)[0]]
    output = tmp_path / "restored"
    run_task(
        tmp_path,
        "restore",
        "--scan",
        root / "backup" / "qr_document.pdf",
        "--recovery-payloads-file",
        root / "shard_payloads_threshold.txt",
        "--output",
        output,
        config=DEFAULT_CONFIG_PATH,
    )
    assert frozen.directory_hashes(output) == snapshot["expected_file_sha256"]
