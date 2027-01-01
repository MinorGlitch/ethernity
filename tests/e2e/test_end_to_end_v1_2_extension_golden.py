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
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast

from ethernity.encoding.framing import Frame, decode_frame, encode_frame
from ethernity.encoding.qr_payloads import decode_qr_payload
from tests.e2e._cli import run_task
from tests.e2e._frozen_files import directory_hashes, read_binary_payload_file, sha256_file

_REPO_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE_ROOT = _REPO_ROOT / "tests" / "fixtures" / "v1_2" / "extension_golden"
_EXTENSION_DOCUMENT_RE = re.compile(
    r"^(qr_document|recovery_document)-(?P<index>\d+)-(?P<doc_id>[0-9a-f]{16})\.pdf$"
)


class TestStableV1_2ExtensionGolden(unittest.TestCase):
    def test_fixture_index_describes_frozen_compatibility_matrix(self) -> None:
        index = self._read_json(_FIXTURE_ROOT / "index.json")
        self.assertEqual(index["version"], "1.2.0")
        self.assertEqual(index["passphrase"], "stable-v1_2-extension-passphrase")
        expected = {
            "raw": ("large_raw_two_extension_chain",),
            "base64": ("gzip_replacement_chain", "v1_0_root_plus_v1_2_extension"),
        }
        self.assertEqual(
            index["profiles"],
            {
                profile: {"path": f"{profile}/index.json", "qr_payload_codec": profile}
                for profile in expected
            },
        )
        for profile, scenarios in expected.items():
            profile_path = _FIXTURE_ROOT / index["profiles"][profile]["path"]
            declared = self._read_json(profile_path)
            self.assertEqual(declared["profile"], profile)
            self.assertEqual(declared["qr_payload_codec"], profile)
            self.assertCountEqual(
                declared["scenarios"],
                [{"id": name, "path": f"{name}/snapshot.json"} for name in scenarios],
            )

    def test_frozen_files_and_binary_payloads_are_intact(self) -> None:
        for scenario_root, snapshot in self._snapshots():
            with self.subTest(scenario=snapshot["scenario_id"], profile=snapshot["profile"]):
                for rel_path, expected_hash in cast(
                    dict[str, str], snapshot["file_hashes"]
                ).items():
                    file = scenario_root / rel_path
                    self.assertTrue(file.exists(), msg=f"missing fixture file: {file}")
                    self.assertEqual(sha256_file(file), expected_hash)

                for fixtures in (
                    cast(dict[str, Any], snapshot["payload_fixtures"]),
                    cast(dict[str, Any], snapshot["shard_fixtures"]),
                ):
                    for fixture in fixtures.values():
                        self._assert_binary_payload_fixture_matches_text(
                            scenario_root,
                            cast(dict[str, str], fixture),
                        )

    def test_frozen_wire_matrix_recovers_latest_state(self) -> None:
        """One recovery per scenario proves compatibility without repeating selector matrices."""
        for scenario_root, snapshot in self._snapshots():
            with self.subTest(scenario=snapshot["scenario_id"], profile=snapshot["profile"]):
                with tempfile.TemporaryDirectory() as tmpdir:
                    output = Path(tmpdir) / "recovered"
                    run_task(
                        output.parent,
                        "restore",
                        "--payloads-file",
                        scenario_root / snapshot["payload_fixtures"]["chain"]["text"],
                        "--output",
                        output,
                        *self._unlock_args(scenario_root, snapshot),
                    )
                    latest_state = sorted(cast(dict[str, str], snapshot["extension_doc_hashes"]))[
                        -1
                    ]
                    self.assertEqual(
                        directory_hashes(output),
                        cast(dict[str, dict[str, str]], snapshot["states"])[latest_state],
                    )

    def test_frozen_extension_documents_retain_their_original_layout(self) -> None:
        for scenario_root, snapshot in self._snapshots():
            chain_dir = scenario_root / str(snapshot["chain_dir"])
            for extension_dir in sorted((chain_dir / "extensions").glob("[0-9][0-9]*")):
                pdf_names = {path.name for path in extension_dir.glob("*.pdf")}
                matches = [_EXTENSION_DOCUMENT_RE.fullmatch(name) for name in pdf_names]
                self.assertTrue(all(matches), msg=f"unexpected extension files: {pdf_names}")
                self.assertEqual(len(pdf_names), 2)
                self.assertEqual(
                    {match.group(1) for match in matches if match is not None},
                    {"qr_document", "recovery_document"},
                )
                self.assertEqual(
                    len(
                        {
                            (match.group("index"), match.group("doc_id"))
                            for match in matches
                            if match is not None
                        }
                    ),
                    1,
                )

    def test_one_representative_pdf_chain_scans_and_recovers(self) -> None:
        scenario_root = _FIXTURE_ROOT / "base64" / "gzip_replacement_chain"
        snapshot = self._read_json(scenario_root / "snapshot.json")
        with tempfile.TemporaryDirectory() as tmpdir:
            output = Path(tmpdir) / "recovered"
            run_task(
                output.parent,
                "restore",
                "--scan",
                scenario_root / str(snapshot["chain_dir"]),
                "--passphrase",
                str(snapshot["passphrase"]),
                "--output",
                output,
            )
            self.assertEqual(
                directory_hashes(output),
                cast(dict[str, dict[str, str]], snapshot["states"])["extension_01"],
            )

    def _snapshots(self) -> list[tuple[Path, dict[str, Any]]]:
        cases: list[tuple[Path, dict[str, Any]]] = []
        root = self._read_json(_FIXTURE_ROOT / "index.json")
        for profile, info in root["profiles"].items():
            index_path = _FIXTURE_ROOT / info["path"]
            index = self._read_json(index_path)
            for scenario in index["scenarios"]:
                snapshot_path = index_path.parent / str(scenario["path"])
                snapshot = self._read_json(snapshot_path)
                self.assertEqual(snapshot["profile"], profile)
                self.assertEqual(snapshot["scenario_id"], scenario["id"])
                cases.append((snapshot_path.parent, snapshot))
        return cases

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def _unlock_args(scenario_root: Path, snapshot: dict[str, Any]) -> list[str]:
        root_shards = cast(dict[str, Any], snapshot["shard_fixtures"]).get("root")
        if root_shards is not None:
            return ["--recovery-payloads-file", str(scenario_root / root_shards["text"])]
        return ["--passphrase", str(snapshot["passphrase"])]

    def _assert_binary_payload_fixture_matches_text(
        self,
        scenario_root: Path,
        fixture: dict[str, str],
    ) -> None:
        text_frames = self._payload_frames(scenario_root / fixture["text"])
        binary_payloads = read_binary_payload_file(scenario_root / fixture["binary"])
        self.assertEqual(len(binary_payloads), len(text_frames))
        for payload, text_frame in zip(binary_payloads, text_frames, strict=True):
            self.assertEqual(decode_frame(payload), text_frame)
            self.assertEqual(payload, encode_frame(text_frame))

    @staticmethod
    def _payload_frames(path: Path) -> list[Frame]:
        return [
            decode_frame(decode_qr_payload(line.strip()))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


if __name__ == "__main__":
    unittest.main()
