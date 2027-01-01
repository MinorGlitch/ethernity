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
import re
from pathlib import Path

import pytest

from tests.e2e._cli import run_task
from tests.e2e._frozen_files import directory_hashes, frozen_frames, sha256_file

ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "v1_2" / "extension_golden"
SCENARIOS = {
    "raw": ("large_raw_two_extension_chain",),
    "base64": ("gzip_replacement_chain", "v1_0_root_plus_v1_2_extension"),
}


def test_fixture_index_describes_frozen_compatibility_matrix() -> None:
    index = json.loads((ROOT / "index.json").read_bytes())
    assert index["version"] == "1.2.0"
    assert index["passphrase"] == "stable-v1_2-extension-passphrase"
    assert index["profiles"] == {
        codec: {"path": f"{codec}/index.json", "qr_payload_codec": codec} for codec in SCENARIOS
    }
    for codec, scenarios in SCENARIOS.items():
        declared = json.loads((ROOT / codec / "index.json").read_bytes())
        assert declared["profile"] == declared["qr_payload_codec"] == codec
        assert sorted(declared["scenarios"], key=lambda row: row["id"]) == [
            {"id": name, "path": f"{name}/snapshot.json"} for name in sorted(scenarios)
        ]


every_chain = pytest.mark.parametrize(
    "profile,scenario", [(codec, name) for codec, names in SCENARIOS.items() for name in names]
)


@every_chain
def test_released_files_and_carriers(profile: str, scenario: str) -> None:
    root = ROOT / profile / scenario
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    assert snapshot["profile"] == profile
    assert snapshot["scenario_id"] == scenario
    for name, digest in snapshot["file_hashes"].items():
        assert sha256_file(root / name) == digest, name
    for group in ("payload_fixtures", "shard_fixtures"):
        for fixture in snapshot[group].values():
            frozen_frames(root / fixture["binary"], root / fixture["text"])

    # Match the released index and document ID on both PDFs of every update.
    extensions = root / snapshot["chain_dir"] / "extensions"
    hashes = snapshot["extension_doc_hashes"]
    assert {f"extension_{p.name}" for p in extensions.glob("[0-9][0-9]*")} == set(hashes)
    for version, digest in hashes.items():
        number = version.removeprefix("extension_")
        suffix = f"{number}-{digest[:16]}.pdf"
        assert re.fullmatch(r"[0-9]+-[0-9a-f]{16}\.pdf", suffix)
        assert {p.name for p in (extensions / number).glob("*.pdf")} == {
            f"qr_document-{suffix}",
            f"recovery_document-{suffix}",
        }


@every_chain
def test_frozen_wire_matrix_recovers_latest_state(
    tmp_path: Path, profile: str, scenario: str
) -> None:
    root = ROOT / profile / scenario
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    shards = snapshot["shard_fixtures"].get("root")
    unlock = (
        ("--recovery-payloads-file", root / shards["text"])
        if shards is not None
        else ("--passphrase", snapshot["passphrase"])
    )
    output = tmp_path / "recovered"
    run_task(
        tmp_path,
        "restore",
        "--payloads-file",
        root / snapshot["payload_fixtures"]["chain"]["text"],
        "--output",
        output,
        *unlock,
    )
    assert directory_hashes(output) == snapshot["states"][max(snapshot["extension_doc_hashes"])]


def test_one_representative_pdf_chain_scans_and_recovers(tmp_path: Path) -> None:
    root = ROOT / "base64" / "gzip_replacement_chain"
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    output = tmp_path / "recovered"
    run_task(
        tmp_path,
        "restore",
        "--scan",
        root / snapshot["chain_dir"],
        "--passphrase",
        snapshot["passphrase"],
        "--output",
        output,
    )
    assert directory_hashes(output) == snapshot["states"]["extension_01"]
