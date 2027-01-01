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
import tempfile
import unittest
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, cast

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto.sharding import decode_shard_payload
from ethernity.encoding.framing import Frame, decode_frame, encode_frame
from ethernity.encoding.qr_payloads import decode_qr_payload
from ethernity.qr.scan import scan_qr_payloads
from tests.e2e._cli import invoke, run_task
from tests.e2e._frozen_files import (
    directory_hashes,
    profile_config_path,
    read_binary_payload_file,
    sha256_file,
)
from tests.e2e._replacement_fixture_support import (
    CASES,
    EMBEDDED,
    EXTERNAL,
    REPLACEMENT_SNAPSHOT_FILENAME,
    ReplacementFrozenCase,
    replacement_cli_args,
)
from tests.support.backups import write_codes

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@cache
def _scan_unchanged_pdf(path: str, _sha256: str) -> tuple[bytes | str, ...]:
    """Decode an immutable PDF once while invalidating the cache when its bytes change."""
    return tuple(scan_qr_payloads([path]))


@dataclass(frozen=True)
class FrozenSheets:
    """What the sheets of a frozen v1.0 backup hold. Its snapshot does not say that."""

    doc_hash: str
    sign_pub: str
    # How many sheets are needed, how many there are, and the length of the secret.
    passphrase: tuple[int, int, int]
    signing_key: tuple[int, int, int] | None = None

    def details_by_file(self) -> dict[str, list[dict[str, Any]]]:
        """Return the same as ``backup_shard_projections`` in the snapshots of later versions."""
        details: dict[str, list[dict[str, Any]]] = {}
        for prefix, key_type, sheets in (
            ("shard", "passphrase", self.passphrase),
            ("signing-key-shard", "signing-seed", self.signing_key),
        ):
            if sheets is None:
                continue
            threshold, count, secret_len = sheets
            for index in range(1, count + 1):
                name = f"{prefix}-{self.doc_hash[:16]}-{index}-of-{count}.pdf"
                details[name] = [
                    {
                        "doc_id": self.doc_hash[:16],
                        "share_index": index,
                        "threshold": threshold,
                        "share_count": count,
                        "key_type": key_type,
                        "secret_len": secret_len,
                        "doc_hash": self.doc_hash,
                        "sign_pub": self.sign_pub,
                    }
                ]
        return details


class FrozenProfileTestCase(unittest.TestCase):
    __test__ = False
    FIXTURE_VERSION = "v1_0"
    PROFILE_NAME = ""
    FROZEN_SHEETS: Mapping[str, FrozenSheets] = {}

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = _FIXTURES / cls.FIXTURE_VERSION / "golden" / cls.PROFILE_NAME
        index = json.loads((cls.root / "index.json").read_text(encoding="utf-8"))
        assert index["profile"] == index["qr_payload_codec"] == cls.PROFILE_NAME
        expected = {"sharded_embedded", "sharded_signing_sharded"}
        if cls.FIXTURE_VERSION == "v1_0":
            expected.update({"file_no_shard", "directory_no_shard", "mixed_no_shard"})
        assert sorted((row["id"], row["path"]) for row in index["scenarios"]) == sorted(
            (name, f"{name}/snapshot.json") for name in expected
        )
        cls._passphrase = index["passphrase"]
        cls.snapshots = {
            row["id"]: json.loads((cls.root / row["path"]).read_text(encoding="utf-8"))
            for row in index["scenarios"]
        }
        cls._prepared_output_root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.config = profile_config_path(cls._prepared_output_root, cls.PROFILE_NAME)
        cls._prepared_replacements: dict[tuple[str, str], Path] = {}

    @property
    def includes_set_ids(self) -> bool:
        return self.FIXTURE_VERSION == "v1_1"

    def test_frozen_file_hashes_match_snapshots(self) -> None:
        for scenario, snapshot in self.snapshots.items():
            with self.subTest(scenario=scenario):
                scenario_root = self.root / scenario
                for rel_path, expected_hash in snapshot["file_hashes"].items():
                    if rel_path.endswith((".txt", ".bin")):
                        file_path = scenario_root / rel_path
                    else:
                        file_path = scenario_root / "backup" / rel_path
                    self.assertTrue(
                        file_path.exists(),
                        msg=f"missing file: {file_path}",
                    )
                    self.assertEqual(sha256_file(file_path), expected_hash)

    def test_frozen_shard_inventory_matches_snapshots(self) -> None:
        expected_version = 2 if self.includes_set_ids else 1
        for scenario, snapshot in self.snapshots.items():
            with self.subTest(scenario=scenario):
                scenario_root = self.root / scenario
                names = self._check_sheet_inventory(scenario_root / "backup", snapshot)
                expected_shard_details = self._expected_shard_details(scenario, snapshot)
                self.assertEqual(names, set(expected_shard_details))
                for shard_records in expected_shard_details.values():
                    self.assertGreaterEqual(len(shard_records), 1)
                    for shard_record in shard_records:
                        if self.includes_set_ids:
                            self.assertEqual(shard_record["version"], expected_version)
                            self.assertIsNotNone(shard_record["set_id"])
                        else:
                            self.assertNotIn("version", shard_record)
                            self.assertNotIn("set_id", shard_record)

    def test_recover_from_frozen_backups(self) -> None:
        for scenario, snapshot in self.snapshots.items():
            with self.subTest(scenario=scenario):
                scenario_root = self.root / scenario
                unlock = (
                    ("--recovery-payloads-file", scenario_root / "shard_payloads_threshold.txt")
                    if int(snapshot["shard_payload_count"]) > 0
                    else ("--passphrase", self._passphrase)
                )
                with tempfile.TemporaryDirectory() as tmpdir:
                    self._restore(Path(tmpdir), scenario_root, *unlock, config=DEFAULT_CONFIG_PATH)

    def _restore(self, workspace: Path, scenario: Path, *unlock: object, config: Path) -> None:
        expected = self.snapshots[scenario.name]["expected_file_sha256"]
        output = workspace / ("restored.bin" if len(expected) == 1 else "restored")
        run_task(
            workspace,
            "restore",
            "--payloads-file",
            scenario / "main_payloads.txt",
            *unlock,
            "--output",
            output,
            config=config,
        )
        self._assert_recovered_hashes(output, expected)

    def _verify_representative_frozen_pdf_backup_recovers(self) -> None:
        scenario_root = self.root / "sharded_signing_sharded"
        snapshot = self.snapshots[scenario_root.name]
        representative_shards = [
            sorted((scenario_root / "backup").glob("shard-*.pdf"))[0],
            sorted((scenario_root / "backup").glob("signing-key-shard-*.pdf"))[0],
        ]
        representative_frames = [
            decode_frame(
                read_binary_payload_file(scenario_root / "shard_payloads_threshold.bin")[0]
            ),
            decode_frame(
                read_binary_payload_file(
                    scenario_root / "signing_key_shard_payloads_threshold.bin"
                )[0]
            ),
        ]
        expected_rows = self._shard_details_from_frames(representative_frames)
        self.assertEqual(
            self._shard_details_by_file(representative_shards),
            {
                path.name: [expected_row]
                for path, expected_row in zip(
                    representative_shards,
                    expected_rows,
                    strict=True,
                )
            },
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            output_path = tmp_path / "restored"
            run_task(
                tmp_path,
                "restore",
                "--scan",
                scenario_root / "backup" / "qr_document.pdf",
                "--recovery-payloads-file",
                scenario_root / "shard_payloads_threshold.txt",
                "--output",
                output_path,
                config=DEFAULT_CONFIG_PATH,
            )
            self._assert_recovered_hashes(
                output_path,
                cast(dict[str, str], snapshot["expected_file_sha256"]),
            )

    def test_binary_payload_fixtures_match_text_frames(self) -> None:
        for scenario in self.snapshots:
            with self.subTest(scenario=scenario):
                scenario_root = self.root / scenario
                binary_payloads = read_binary_payload_file(scenario_root / "main_payloads.bin")
                text_payloads = [
                    decode_qr_payload(line)
                    for line in (scenario_root / "main_payloads.txt")
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if line.strip()
                ]
                self.assertEqual(binary_payloads, text_payloads)
                for payload in binary_payloads:
                    self.assertEqual(encode_frame(decode_frame(payload)), payload)

    def test_shard_binary_payload_fixtures_decode_and_match_semantics(self) -> None:
        expected_version = 2 if self.includes_set_ids else 1
        for scenario, snapshot in self.snapshots.items():
            with self.subTest(scenario=scenario):
                scenario_root = self.root / scenario
                expected_shard_details = self._expected_shard_details(scenario, snapshot)
                shard_set_labels: dict[str, str] = {}
                self._assert_shard_binary_fixture_matches_snapshot(
                    scenario_root / "shard_payloads_threshold.bin",
                    scenario_root / "shard_payloads_threshold.txt",
                    sorted((scenario_root / "backup").glob("shard-*.pdf")),
                    expected_version=expected_version,
                    expected_shard_details=expected_shard_details,
                    shard_set_labels=shard_set_labels,
                )
                self._assert_shard_binary_fixture_matches_snapshot(
                    scenario_root / "signing_key_shard_payloads_threshold.bin",
                    scenario_root / "signing_key_shard_payloads_threshold.txt",
                    sorted((scenario_root / "backup").glob("signing-key-shard-*.pdf")),
                    expected_version=expected_version,
                    expected_shard_details=expected_shard_details,
                    shard_set_labels=shard_set_labels,
                )

    def _replacement_cases(self) -> Iterator[tuple[Path, ReplacementFrozenCase]]:
        for scenario in self.snapshots:
            if self.PROFILE_NAME == "raw" or scenario == "sharded_embedded":
                for case in CASES.get(scenario, ()):
                    yield self.root / scenario, case

    def test_replacement_from_frozen_backups_matches_snapshots(self) -> None:
        for scenario, case in self._replacement_cases():
            with self.subTest(scenario=scenario.name, replacement_case=case.case_id):
                snapshot = json.loads(
                    (scenario / REPLACEMENT_SNAPSHOT_FILENAME).read_text(encoding="utf-8")
                )
                output = self._prepared_replacement_output(scenario, case)
                self._assert_replacement_hashes(output, snapshot["mint_cases"][case.case_id])

    def test_replacement_passphrase_shards_recover_original_payloads(self) -> None:
        for scenario, case in self._replacement_cases():
            if case.recovery is None:
                continue
            with self.subTest(scenario=scenario.name, replacement_case=case.case_id):
                output = self._prepared_replacement_output(scenario, case)
                with tempfile.TemporaryDirectory() as tmpdir:
                    workspace = Path(tmpdir)
                    sheets = sorted(output.glob("shard-*.pdf"))[: case.recovery[0]]
                    codes = self._write_scanned_payloads(sheets, workspace / "shards.txt")
                    self._restore(
                        workspace, scenario, "--recovery-payloads-file", codes, config=self.config
                    )

    def _verify_followup_replacement(self, *, replace_one: bool) -> None:
        scenario = self.root / "sharded_signing_sharded"
        first = self._prepared_replacement_output(scenario, EXTERNAL)
        assert EXTERNAL.signing is not None
        sheets = sorted(first.glob("signing-key-shard-*.pdf"))[: EXTERNAL.signing[0]]
        replace_args = (
            "replace-recovery-docs",
            "--payloads-file",
            scenario / "main_payloads.txt",
            "--recovery-payloads-file",
            scenario / "shard_payloads_threshold.txt",
            "--signing-key-payloads-file",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            signing = self._write_scanned_payloads(sheets, workspace / "signing.txt")
            if replace_one:
                rotated = workspace / "rotated"
                run_task(
                    workspace,
                    *replace_args,
                    signing,
                    "--signing-key-replacement-count",
                    1,
                    "--no-passphrase-recovery",
                    "--output-dir",
                    rotated,
                    config=self.config,
                )
                [new_sheet] = rotated.glob("signing-key-shard-*.pdf")
                signing = self._write_scanned_payloads(
                    [sheets[0], new_sheet], workspace / "rotated.txt"
                )

            followup = workspace / "followup"
            run_task(
                workspace,
                *replace_args,
                signing,
                "--recovery-threshold",
                2,
                "--recovery-count",
                3,
                "--output-dir",
                followup,
                config=self.config,
            )
            recovery = self._write_scanned_payloads(
                sorted(followup.glob("shard-*.pdf"))[:2], workspace / "recovery.txt"
            )
            self._restore(
                workspace, scenario, "--recovery-payloads-file", recovery, config=self.config
            )

    def _mixed_shard_payloads(
        self, workspace: Path, scenario: Path, case: ReplacementFrozenCase, pattern: str
    ) -> Path:
        """Take one sheet from each of two independently issued replacement sets."""
        self.assertTrue(self.includes_set_ids)
        first = self._prepared_replacement_output(scenario, case)
        second = workspace / "second"
        run_task(
            workspace,
            *replacement_cli_args(case, scenario, self._passphrase, second),
            config=self.config,
        )
        first_shards = sorted(first.glob(pattern))
        second_shards = sorted(second.glob(pattern))
        self.assertGreaterEqual(len(first_shards), 2)
        self.assertGreaterEqual(len(second_shards), 2)

        frames = []
        ids = []
        for path in (first_shards[0], second_shards[1]):
            scanned = self._valid_scanned_frames([path], qr_payload_codec=self.PROFILE_NAME)
            set_id = self._frame_shard_details(scanned[0])["set_id"]
            self.assertEqual(len(set_id), 32)
            ids.append(set_id)
            frames.extend(scanned)
        self.assertNotEqual(ids[0], ids[1])
        return write_codes(workspace / "mixed.txt", frames)

    def _assert_mixed_sets_rejected(self, workspace: Path, *args: object) -> None:
        result = invoke(workspace, "run", "--config", self.config, *args, "--yes")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not mutually compatible", (result.stderr or result.stdout).lower())

    def _reject_mixed_signing_shards(self) -> None:
        scenario = self.root / "sharded_signing_sharded"
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            mixed = self._mixed_shard_payloads(
                workspace, scenario, EXTERNAL, "signing-key-shard-*.pdf"
            )
            self._assert_mixed_sets_rejected(
                workspace,
                "replace-recovery-docs",
                "--payloads-file",
                scenario / "main_payloads.txt",
                "--recovery-payloads-file",
                scenario / "shard_payloads_threshold.txt",
                "--signing-key-payloads-file",
                mixed,
                "--signing-key-replacement-count",
                1,
                "--no-passphrase-recovery",
                "--output-dir",
                workspace / "rejected-signing-replacement",
            )

    def _reject_mixed_passphrase_shards(self) -> None:
        scenario = self.root / "sharded_embedded"
        with tempfile.TemporaryDirectory() as tmpdir:
            workspace = Path(tmpdir)
            mixed = self._mixed_shard_payloads(workspace, scenario, EMBEDDED, "shard-*.pdf")
            self._assert_mixed_sets_rejected(
                workspace,
                "restore",
                "--payloads-file",
                scenario / "main_payloads.txt",
                "--recovery-payloads-file",
                mixed,
                "--output",
                workspace / "rejected-restore",
            )

    def _expected_shard_details(
        self, scenario: str, snapshot: dict[str, object]
    ) -> dict[str, list[dict[str, Any]]]:
        """Return what each sheet of a frozen backup holds, by file name."""
        recorded = snapshot.get("backup_shard_projections")
        if recorded is not None:
            return cast(dict[str, list[dict[str, Any]]], recorded)
        if not snapshot["expected_shard_pdfs"] and not snapshot["expected_signing_key_shard_pdfs"]:
            return {}
        sheets = self.FROZEN_SHEETS.get(scenario)
        if sheets is None:
            self.fail(f"nothing says what the sheets of {scenario} hold")
        return sheets.details_by_file()

    def _check_sheet_inventory(self, folder: Path, snapshot: dict[str, Any]) -> set[str]:
        recovery = {path.name for path in folder.glob("shard-*.pdf")}
        signing = {path.name for path in folder.glob("signing-key-shard-*.pdf")}
        self.assertEqual(len(recovery), int(snapshot["expected_shard_pdfs"]))
        self.assertEqual(len(signing), int(snapshot["expected_signing_key_shard_pdfs"]))
        return recovery | signing

    def _prepared_replacement_output(self, scenario: Path, case: ReplacementFrozenCase) -> Path:
        key = (scenario.name, case.case_id)
        if key not in self._prepared_replacements:
            # Retry a failed command in a fresh directory, away from any partial output.
            workspace = Path(tempfile.mkdtemp(dir=self._prepared_output_root))
            output = workspace / "replacement"
            run_task(
                workspace,
                *replacement_cli_args(case, scenario, self._passphrase, output),
                config=self.config,
            )
            self._prepared_replacements[key] = output
        return self._prepared_replacements[key]

    def _assert_replacement_hashes(self, output_dir: Path, snapshot: dict[str, Any]) -> None:
        expected_shard_details = cast(
            dict[str, list[dict[str, Any]]], snapshot["shard_projections"]
        )
        actual_shard_details = self._shard_details_by_file(
            sorted(output_dir.glob("*.pdf")),
            qr_payload_codec=self.PROFILE_NAME,
        )
        self.assertEqual(actual_shard_details, expected_shard_details)
        self._check_sheet_inventory(output_dir, snapshot)

    def _write_scanned_payloads(self, pdf_paths: list[Path], destination: Path) -> Path:
        frames = self._valid_scanned_frames(pdf_paths, qr_payload_codec=self.PROFILE_NAME)
        self.assertTrue(frames)
        return write_codes(destination, frames)

    def _shard_details_by_file(
        self,
        pdf_paths: list[Path],
        *,
        qr_payload_codec: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        shard_set_labels: dict[str, str] = {}
        shard_records_by_file: dict[str, list[dict[str, Any]]] = {}
        for pdf_path in pdf_paths:
            shard_records: list[dict[str, Any]] = []
            for frame in self._valid_scanned_frames(
                [pdf_path],
                qr_payload_codec=qr_payload_codec,
            ):
                shard_record = self._normalize_shard_details(
                    self._frame_shard_details(frame),
                    shard_set_labels=shard_set_labels,
                )
                if shard_record not in shard_records:
                    shard_records.append(shard_record)
            shard_records_by_file[pdf_path.name] = shard_records
        return shard_records_by_file

    def _normalize_shard_details(
        self,
        details: dict[str, Any],
        *,
        shard_set_labels: dict[str, str],
    ) -> dict[str, Any]:
        normalized = dict(details)
        if not self.includes_set_ids:
            return normalized
        set_id = cast(str | None, normalized.get("set_id"))
        if set_id is None:
            return normalized
        label = shard_set_labels.get(set_id)
        if label is None:
            label = f"set-{len(shard_set_labels) + 1}"
            shard_set_labels[set_id] = label
        normalized["set_id"] = label
        return normalized

    def _valid_scanned_frames(
        self,
        pdf_paths: list[Path],
        *,
        qr_payload_codec: str | None = None,
    ) -> list[Frame]:
        payloads = self._scanned_payloads(pdf_paths)
        frames = []
        for payload in payloads:
            try:
                frame = self._decode_scanned_frame(payload, qr_payload_codec=qr_payload_codec)
            except ValueError:
                continue
            frames.append(frame)
        return frames

    @staticmethod
    def _decode_scanned_frame(
        payload: bytes | str,
        *,
        qr_payload_codec: str | None = None,
    ) -> Frame:
        if qr_payload_codec == "base64":
            return decode_frame(decode_qr_payload(payload))
        if qr_payload_codec == "raw":
            if isinstance(payload, str):
                raise ValueError("raw QR payload must decode to bytes")
            return decode_frame(payload)
        if isinstance(payload, bytes):
            try:
                return decode_frame(payload)
            except ValueError:
                pass
        return decode_frame(decode_qr_payload(payload))

    def _scanned_payloads(self, pdf_paths: list[Path]) -> list[bytes | str]:
        payloads: list[bytes | str] = []
        for path in pdf_paths:
            resolved = path.resolve()
            payloads.extend(_scan_unchanged_pdf(str(resolved), sha256_file(resolved)))
        return payloads

    def _frame_shard_details(self, frame: Frame) -> dict[str, Any]:
        payload = decode_shard_payload(frame.data)
        details: dict[str, Any] = {
            "doc_id": frame.doc_id.hex(),
            "share_index": payload.share_index,
            "threshold": payload.threshold,
            "share_count": payload.share_count,
            "key_type": payload.key_type,
            "secret_len": payload.secret_len,
            "doc_hash": payload.doc_hash.hex(),
            "sign_pub": payload.sign_pub.hex(),
        }
        if self.includes_set_ids:
            details["version"] = payload.version
            details["set_id"] = None if payload.shard_set_id is None else payload.shard_set_id.hex()
        return details

    def _assert_shard_binary_fixture_matches_snapshot(
        self,
        binary_path: Path,
        text_path: Path,
        pdf_paths: list[Path],
        *,
        expected_version: int,
        expected_shard_details: dict[str, list[dict[str, Any]]],
        shard_set_labels: dict[str, str],
    ) -> None:
        if not binary_path.exists():
            self.assertFalse(text_path.exists())
            self.assertEqual(pdf_paths, [])
            return
        payloads = read_binary_payload_file(binary_path)
        text_payloads = [
            decode_qr_payload(line)
            for line in text_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(payloads, text_payloads)
        frames = [decode_frame(payload) for payload in payloads]
        self.assertGreaterEqual(len(frames), 1, msg=f"missing shard payloads in {binary_path}")
        self._assert_shard_frame_versions(frames, expected_version=expected_version)
        expected_pdf_paths = pdf_paths[: len(frames)]
        self.assertEqual(len(expected_pdf_paths), len(frames))
        self.assertEqual(
            self._shard_details_from_frames(
                frames,
                shard_set_labels=shard_set_labels,
            ),
            [expected_shard_details[path.name][0] for path in expected_pdf_paths],
        )

    def _assert_shard_frame_versions(self, frames: list[Frame], *, expected_version: int) -> None:
        for frame in frames:
            payload = decode_shard_payload(frame.data)
            self.assertEqual(payload.version, expected_version)
            if self.includes_set_ids:
                self.assertIsNotNone(payload.shard_set_id)
            else:
                self.assertIsNone(payload.shard_set_id)

    def _shard_details_from_frames(
        self,
        frames: list[Frame],
        *,
        shard_set_labels: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        labels = {} if shard_set_labels is None else shard_set_labels
        return [
            self._normalize_shard_details(
                self._frame_shard_details(frame),
                shard_set_labels=labels,
            )
            for frame in frames
        ]

    def _assert_recovered_hashes(self, output_path: Path, expected: dict[str, str]) -> None:
        expected_paths = set(expected.keys())
        if output_path.is_file():
            self.assertEqual(len(expected_paths), 1)
            only_path = next(iter(expected_paths))
            self.assertEqual(sha256_file(output_path), expected[only_path])
            return

        self.assertTrue(output_path.is_dir(), msg=f"missing restored output: {output_path}")
        self.assertEqual(directory_hashes(output_path), expected)
