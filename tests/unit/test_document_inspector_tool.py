from __future__ import annotations

import hashlib
import json
import unittest
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from unittest import mock

import tooling.document_inspector as inspector
from tooling.document_inspector_app.analysis import _parse_text_to_frames
from tooling.document_inspector_app.constants import MODE_AUTO

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.signing import derive_public_key, encode_auth_payload, sign_auth
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import VERSION, Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import QR_PAYLOAD_CODEC_BASE64, encode_qr_payload
from ethernity.extensions.build import _build_extension_document
from ethernity.formats.document_codec import build_manifest_and_payload, encode_backup_document
from ethernity.formats.manifest import BackupFile
from ethernity.workflows.recovery import frame_inputs
from ethernity.workflows.shared.operation_types import InputFile
from tests.support.quick_age import encrypt_quickly
from tests.unit.extension_samples import CHUNKING

_REPO_ROOT = Path(__file__).resolve().parents[2]
_V1_0_FIXTURES_ROOT = _REPO_ROOT / "tests" / "fixtures" / "v1_0" / "golden" / "base64"
_V1_1_FIXTURES_ROOT = _REPO_ROOT / "tests" / "fixtures" / "v1_1" / "golden" / "base64"
_V1_0_PASSPHRASE = "stable-v1-baseline-passphrase"
_V1_1_PASSPHRASE = "stable-v1_1-golden-passphrase"
_EXTENSION_TEST_PASSPHRASE = "document-inspector-extension-passphrase"
_ROOT_SEED = b"\x41" * 32
_OTHER_SEED = b"\x42" * 32


def _backup_shards(scenario_root: Path) -> list[Path]:
    return sorted((scenario_root / "backup").glob("shard-*.pdf"))


def _payload_text_from_frames(frames: Iterable[Frame]) -> str:
    lines: list[str] = []
    for frame in frames:
        payload = encode_qr_payload(encode_frame(frame), codec=QR_PAYLOAD_CODEC_BASE64)
        lines.append(payload.decode("ascii") if isinstance(payload, bytes) else payload)
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class _Document:
    """The codes of an encrypted document, without a signature."""

    frames: tuple[Frame, ...]
    doc_hash: bytes

    def signed(self, signing_seed: bytes) -> tuple[Frame, ...]:
        sign_pub = derive_public_key(signing_seed)
        auth_frame = Frame(
            version=VERSION,
            frame_type=FrameType.AUTH,
            doc_id=self.frames[0].doc_id,
            index=0,
            total=1,
            data=encode_auth_payload(
                self.doc_hash,
                sign_pub=sign_pub,
                signature=sign_auth(self.doc_hash, sign_pub=sign_pub, sign_priv=signing_seed),
            ),
        )
        return (*self.frames, auth_frame)


def _encrypted(plaintext: bytes) -> _Document:
    ciphertext = encrypt_quickly(plaintext, _EXTENSION_TEST_PASSPHRASE)
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    frames = chunk_payload(
        ciphertext,
        doc_id=doc_id,
        frame_type=FrameType.MAIN_DOCUMENT,
        chunk_size=400,
    )
    return _Document(tuple(frames), doc_hash)


@cache
def _root(path: str, data: bytes, mtime: int) -> _Document:
    """An original with one file, which holds the signing seed ``_ROOT_SEED``."""

    manifest, payload = build_manifest_and_payload(
        (BackupFile(path=path, data=data, mtime=mtime),),
        sealed=False,
        signing_seed=_ROOT_SEED,
        input_origin="directory",
        input_roots=("demo",),
    )
    return _encrypted(encode_backup_document(payload, manifest))


@cache
def _extension(
    path: str,
    data: bytes,
    mtime: int,
    *,
    parent_doc_hash: bytes,
    root_doc_hash: bytes,
    reuses_chunk: bool = False,
) -> _Document:
    """Extension 1 with one file. With ``reuses_chunk`` it only names what the file holds."""

    extension = _build_extension_document(
        index=1,
        parent_doc_hash=parent_doc_hash,
        root_doc_hash=root_doc_hash,
        chunking=CHUNKING,
        input_files=(InputFile(source_path=None, relative_path=path, data=data, mtime=mtime),),
        existing_file_sizes={},
        existing_chunks={hashlib.sha256(data).digest(): data} if reuses_chunk else {},
    )
    return _encrypted(extension.document.encode())


def _alpha_root() -> _Document:
    return _root("alpha.txt", b"root-alpha\n", 1712666401)


def _docs_root() -> _Document:
    return _root("docs/root.txt", b"root\n", 1712666400)


def _extension_of(
    root: _Document, path: str, data: bytes, mtime: int, *, reuses_chunk: bool = False
) -> _Document:
    return _extension(
        path,
        data,
        mtime,
        parent_doc_hash=root.doc_hash,
        root_doc_hash=root.doc_hash,
        reuses_chunk=reuses_chunk,
    )


class TestDocumentInspectorTool(unittest.TestCase):
    def _decoded_trust_report(self, result: inspector.InspectionResult) -> dict[str, object]:
        decoded_report = json.loads(result.report_json)
        report_trust = decoded_report.get("trust_diagnostic")
        if result.trust_diagnostic is None:
            self.assertIsNone(report_trust)
            return decoded_report

        self.assertIsNotNone(report_trust)
        self.assertEqual(report_trust["status"], result.trust_diagnostic.status)
        self.assertEqual(report_trust["code"], result.trust_diagnostic.code)
        self.assertEqual(report_trust["message"], result.trust_diagnostic.message)
        self.assertEqual(report_trust["details"], result.trust_diagnostic.details)
        self.assertIn(
            f"Trust message: {result.trust_diagnostic.message}",
            result.trust_diagnostics_text,
        )
        if result.trust_diagnostic.code is not None:
            self.assertIn(
                f"Trust code: {result.trust_diagnostic.code}",
                result.trust_diagnostics_text,
            )
        return decoded_report

    def test_inspect_main_payloads_exposes_round_trip_views(self) -> None:
        payload_text = (_V1_0_FIXTURES_ROOT / "file_no_shard" / "main_payloads.txt").read_text(
            encoding="utf-8"
        )

        result = inspector.inspect_pasted_text(
            payload_text,
            selected_mode=inspector.MODE_AUTO,
            passphrase=_V1_0_PASSPHRASE,
            source_label="fixture main payloads",
        )

        self.assertEqual(result.input_mode, inspector.MODE_PAYLOADS)
        self.assertEqual(result.parsed_frame_count, 3)
        self.assertIn("MAIN FRAME", result.combined_fallback_text)
        self.assertIn("AUTH FRAME", result.combined_fallback_text)
        self.assertIsNotNone(result.document_json_text)
        self.assertEqual(len(result.files), 1)
        self.assertIn("payload_codec", result.document_json_text or "")
        decoded_report = self._decoded_trust_report(result)
        self.assertIn("document", decoded_report)
        self.assertEqual(result.trust_diagnostic.code, None)
        self.assertEqual(result.trust_diagnostic.message, "root backup signing key verified")

    def test_inspect_shard_payloads_recovers_passphrase(self) -> None:
        payload_text = (
            _V1_1_FIXTURES_ROOT / "sharded_embedded" / "shard_payloads_threshold.txt"
        ).read_text(encoding="utf-8")

        result = inspector.inspect_pasted_text(
            payload_text,
            selected_mode=inspector.MODE_AUTO,
            passphrase=None,
            source_label="fixture shard payloads",
        )

        self.assertEqual(result.parsed_frame_count, 2)
        self.assertEqual(len(result.recovered_secrets), 1)
        secret = result.recovered_secrets[0]
        self.assertEqual(secret.label, "passphrase")
        self.assertEqual(secret.status, "recoverable")
        self.assertIn(_V1_1_PASSPHRASE, secret.detail_text)

    def test_collect_scan_files_recurses_directory(self) -> None:
        files = inspector._collect_scan_files([_V1_0_FIXTURES_ROOT / "file_no_shard" / "backup"])

        self.assertGreaterEqual(len(files), 2)
        self.assertTrue(any(path.name == "qr_document.pdf" for path in files))
        self.assertTrue(all(path.suffix.lower() == ".pdf" for path in files))

    def test_payload_text_from_scan_paths_decodes_fixture_pdf(self) -> None:
        payload_text, warnings = inspector._payload_text_from_scan_paths(
            [_V1_0_FIXTURES_ROOT / "file_no_shard" / "backup" / "qr_document.pdf"]
        )

        self.assertEqual(warnings, [])
        result = inspector.inspect_pasted_text(
            payload_text,
            selected_mode=inspector.MODE_AUTO,
            passphrase=_V1_0_PASSPHRASE,
            source_label="fixture qr document",
        )
        self.assertEqual(result.parsed_frame_count, 3)

    def test_payload_text_from_multiple_shard_pdfs_reaches_quorum(self) -> None:
        scenario_root = _V1_1_FIXTURES_ROOT / "sharded_embedded"
        shard_paths = _backup_shards(scenario_root)
        payload_text, warnings = inspector._payload_text_from_scan_paths(shard_paths[:2])

        self.assertEqual(warnings, [])
        result = inspector.inspect_pasted_text(
            payload_text,
            selected_mode=inspector.MODE_AUTO,
            passphrase=None,
            source_label="fixture shard pdfs",
        )

        self.assertEqual(result.parsed_frame_count, 2)
        self.assertEqual(len(result.recovered_secrets), 1)
        self.assertEqual(result.recovered_secrets[0].status, "recoverable")

    def test_combined_backup_and_shards_auto_decrypts_from_recovered_passphrase(self) -> None:
        scenario_root = _V1_1_FIXTURES_ROOT / "sharded_embedded"
        shard_paths = _backup_shards(scenario_root)
        payload_text, warnings = inspector._payload_text_from_scan_paths(
            [scenario_root / "backup" / "qr_document.pdf", *shard_paths[:2]]
        )

        self.assertEqual(warnings, [])
        result = inspector.inspect_pasted_text(
            payload_text,
            selected_mode=inspector.MODE_AUTO,
            passphrase=None,
            source_label="fixture backup plus shards",
        )

        self.assertIsNotNone(result.document_json_text)
        self.assertGreaterEqual(len(result.files), 1)
        self.assertIn("Decrypted via: recovered passphrase shards", result.summary_text)

    def test_inspect_extension_payloads_require_root_backup_key(self) -> None:
        extension = _extension(
            "docs/notes.txt",
            b"extension-only file\n",
            1712666400,
            parent_doc_hash=b"\x10" * 32,
            root_doc_hash=b"\x20" * 32,
        )

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames(extension.signed(_ROOT_SEED)),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="extension payloads",
        )

        self.assertIsNone(result.document_json_text)
        self.assertEqual(result.files, ())
        self.assertIn(
            (
                "Document decode failed: latest supplied recovery head could not be trusted: "
                "extension preview requires the root backup to validate the root signing key"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust status: refused", result.trust_diagnostics_text)
        self.assertIn("Failure stage: root_key_context", result.trust_diagnostics_text)
        self.assertIn("Validated head: none", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "RECOVERY_HEAD_UNTRUSTED")
        self.assertEqual(result.trust_diagnostic.details["latest_head_index"], 1)

    def test_inspect_root_payloads_rejects_invalid_auth(self) -> None:
        result = inspector.inspect_pasted_text(
            _payload_text_from_frames(_alpha_root().signed(_OTHER_SEED)),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root payloads",
        )

        self.assertIsNone(result.document_json_text)
        self.assertEqual(result.files, ())
        self.assertIn(
            (
                "Document decode failed: embedded signing seed does not match "
                "the verified root AUTH signing key"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust code: ROOT_SIGNING_KEY_MISMATCH", result.trust_diagnostics_text)
        self.assertIn("Failure stage: root_signing_key", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "ROOT_SIGNING_KEY_MISMATCH")
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], None)

    def test_chain_recovery_requires_verified_root_auth(self) -> None:
        root = _docs_root()
        extension = _extension_of(root, "docs/root.txt", b"root!\n", 1712666401)

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames([*root.frames, *extension.signed(_ROOT_SEED)]),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus extension payloads",
        )

        self.assertIsNone(result.document_json_text)
        self.assertIn(
            (
                "Document decode failed: latest supplied recovery head could not be trusted: "
                "extension import recovery requires verified root AUTH"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust code: RECOVERY_HEAD_UNTRUSTED", result.trust_diagnostics_text)
        self.assertIn("Failure stage: auth", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "RECOVERY_HEAD_UNTRUSTED")
        self.assertEqual(result.trust_diagnostic.details["latest_head_index"], 1)
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], None)

    def test_chain_recovery_rejects_root_signing_key_mismatch(self) -> None:
        root = _docs_root()
        extension = _extension_of(root, "docs/root.txt", b"root!\n", 1712666401)

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames([*root.signed(_OTHER_SEED), *extension.signed(_ROOT_SEED)]),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus extension payloads",
        )

        self.assertIsNone(result.document_json_text)
        self.assertIn(
            (
                "Document decode failed: embedded signing seed does not match "
                "the verified root AUTH signing key"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust code: ROOT_SIGNING_KEY_MISMATCH", result.trust_diagnostics_text)
        self.assertIn("Failure stage: root_signing_key", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "ROOT_SIGNING_KEY_MISMATCH")
        self.assertEqual(result.trust_diagnostic.details["latest_head_index"], 1)
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], None)

    def test_chain_recovery_without_the_reused_chunks_fails_closed(self) -> None:
        root = _alpha_root()
        extension = _extension_of(
            root,
            "docs/notes.txt",
            b"data that the root does not have\n",
            1712666400,
            reuses_chunk=True,
        )

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames([*root.signed(_ROOT_SEED), *extension.signed(_ROOT_SEED)]),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus extension with reused chunks",
        )

        self.assertIsNone(result.document_json_text)
        self.assertEqual(result.files, ())
        self.assertIn(
            (
                "Document decode failed: latest supplied recovery head could not be trusted: "
                "extension file references unresolved chunk_id: docs/notes.txt"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust status: refused", result.trust_diagnostics_text)
        self.assertIn("Failure stage: files", result.trust_diagnostics_text)
        self.assertIn("Validated head: index=0", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "RECOVERY_HEAD_UNTRUSTED")
        self.assertEqual(result.trust_diagnostic.details["latest_head_index"], 1)
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], 0)

    def test_inspect_root_and_extension_payloads_reconstructs_latest_state(self) -> None:
        root = _alpha_root()
        extension = _extension_of(root, "beta.txt", b"extension-beta\n", 1712666402)

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames([*root.signed(_ROOT_SEED), *extension.signed(_ROOT_SEED)]),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus extension payloads",
        )

        self.assertIn("Decoded document kind: extension_chain", result.summary_text)
        self.assertEqual({record.path for record in result.files}, {"alpha.txt", "beta.txt"})
        decoded = json.loads(result.document_json_text or "{}")
        self.assertEqual(decoded["kind"], "extension_chain")
        self.assertEqual(decoded["root"]["auth_status"], "verified")
        self.assertTrue(decoded["root"]["root_signing_key_verified"])
        self.assertEqual(decoded["latest_state"]["file_count"], 2)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, None)
        self.assertEqual(result.trust_diagnostic.message, "latest supplied recovery head trusted")
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], 1)
        self.assertEqual(result.trust_diagnostic.details["validated_head_auth_status"], "verified")
        self.assertEqual(
            result.trust_diagnostic.details["validated_head_root_signing_key_verified"], True
        )
        self.assertIn(
            "Signing key: derived from the root backup",
            result.trust_diagnostics_text,
        )
        self.assertIn(
            "Extension signatures: verified against the root key for 1 extension(s)",
            result.trust_diagnostics_text,
        )

    def test_chain_recovery_extension_signing_key_mismatch_fails_closed(self) -> None:
        root = _alpha_root()
        extension = _extension_of(root, "beta.txt", b"extension-beta\n", 1712666402)

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames([*root.signed(_ROOT_SEED), *extension.signed(_OTHER_SEED)]),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus extension payloads",
        )

        self.assertIsNone(result.document_json_text)
        self.assertIn(
            (
                "Document decode failed: latest supplied recovery head could not be trusted: "
                "extension AUTH signing key does not match root signing key"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust code: RECOVERY_HEAD_UNTRUSTED", result.trust_diagnostics_text)
        self.assertIn("Failure stage: auth", result.trust_diagnostics_text)
        self.assertIn("Validated head: index=0", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "RECOVERY_HEAD_UNTRUSTED")
        self.assertEqual(result.trust_diagnostic.details["latest_head_index"], 1)
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], 0)

    def test_inspect_valid_root_and_bad_extension_refuses_partial_recovery(self) -> None:
        bad_extension = _encrypted(b"not-an-extension-document")

        result = inspector.inspect_pasted_text(
            _payload_text_from_frames(
                [*_alpha_root().signed(_ROOT_SEED), *bad_extension.signed(_ROOT_SEED)]
            ),
            selected_mode=inspector.MODE_AUTO,
            passphrase=_EXTENSION_TEST_PASSPHRASE,
            source_label="root plus broken extension",
        )

        self.assertIsNone(result.document_json_text)
        self.assertIn(
            (
                "Document decode failed: latest supplied recovery head could not be trusted: "
                "some decoded documents failed reassembly or document decoding; "
                "refusing partial recovery"
            ),
            result.diagnostics_text,
        )
        self.assertIn("Trust code: RECOVERY_HEAD_UNTRUSTED", result.trust_diagnostics_text)
        self.assertIn("Failure stage: decode", result.trust_diagnostics_text)
        self.assertIn("Validated head: index=0", result.trust_diagnostics_text)
        self._decoded_trust_report(result)
        self.assertIsNotNone(result.trust_diagnostic)
        self.assertEqual(result.trust_diagnostic.code, "RECOVERY_HEAD_UNTRUSTED")
        self.assertEqual(result.trust_diagnostic.details["validated_head_index"], 0)

    def test_build_batch_report_includes_success_and_error_entries(self) -> None:
        entries = [
            inspector.BatchReportEntry(
                source_label="good",
                source_path="/tmp/good.pdf",
                frame_count=3,
                doc_ids=("abcd",),
                frame_types=("AUTH", "MAIN_DOCUMENT"),
                warnings=("warn-1",),
                error=None,
            ),
            inspector.BatchReportEntry(
                source_label="bad",
                source_path="/tmp/bad.pdf",
                frame_count=0,
                doc_ids=(),
                frame_types=(),
                warnings=(),
                error="scan failed",
            ),
        ]

        text, json_text = inspector.build_batch_report(entries)
        decoded = json.loads(json_text)

        self.assertIn("/tmp/good.pdf", text)
        self.assertIn("ERROR - scan failed", text)
        self.assertEqual(len(decoded["entries"]), 2)


if __name__ == "__main__":
    unittest.main()


def test_auto_input_decodes_each_payload_once():
    frames = [Frame(1, FrameType.MAIN_DOCUMENT, b"D" * 8, index, 3, b"data") for index in range(3)]
    text = "\n".join(str(encode_qr_payload(encode_frame(frame))) for frame in frames)
    with mock.patch.object(frame_inputs, "decode_frame", wraps=frame_inputs.decode_frame) as decode:
        mode, parsed = _parse_text_to_frames(text, selected_mode=MODE_AUTO)
    assert mode == "payload"
    assert parsed == frames
    assert decode.call_count == len(frames)
