from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from unittest import mock

import pytest
import tooling.document_inspector as inspector
from tooling.document_inspector_app.analysis import _parse_text_to_frames
from tooling.document_inspector_app.constants import MODE_AUTO

from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.chunking import chunk_payload
from ethernity.encoding.framing import Frame, FrameType, encode_frame
from ethernity.encoding.qr_payloads import QR_PAYLOAD_CODEC_BASE64, encode_qr_payload
from ethernity.extensions.build import _build_extension_document
from ethernity.formats.document_codec import build_manifest_and_payload, encode_backup_document
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.shared.file_inputs import InputFile
from ethernity.jobs.shared.recovery import frame_inputs
from tests import PROJECT_ROOT
from tests.support.backups import CHUNKING, auth_frame, encrypt_quickly

_V1_0_FIXTURES_ROOT = PROJECT_ROOT / "tests" / "fixtures" / "v1_0" / "golden" / "base64"
_V1_1_FIXTURES_ROOT = PROJECT_ROOT / "tests" / "fixtures" / "v1_1" / "golden" / "base64"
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
        return (*self.frames, auth_frame(self.doc_hash, signing_seed=signing_seed))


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


def _check_report(result: inspector.InspectionResult) -> dict[str, object]:
    report = json.loads(result.report_json)
    trust = result.trust_diagnostic
    assert trust is not None
    diagnostic = report["trust_diagnostic"]
    assert diagnostic["status"] == trust.status
    assert diagnostic["code"] == trust.code
    assert diagnostic["message"] == trust.message
    assert diagnostic["details"] == trust.details
    assert f"Trust message: {trust.message}" in result.trust_diagnostics_text
    if trust.code is not None:
        assert f"Trust code: {trust.code}" in result.trust_diagnostics_text
    return report


@pytest.mark.slow
def test_scan_and_inspect_main_payloads_exposes_round_trip_views() -> None:
    scenario = _V1_0_FIXTURES_ROOT / "file_no_shard"
    payload_text, warnings = inspector._payload_text_from_scan_paths(
        [scenario / "backup" / "qr_document.pdf"]
    )
    assert warnings == []
    expected = (scenario / "main_payloads.txt").read_text(encoding="utf-8")
    assert sorted(payload_text.splitlines()) == sorted(expected.splitlines())
    result = inspector.inspect_pasted_text(
        payload_text,
        selected_mode=inspector.MODE_AUTO,
        passphrase=_V1_0_PASSPHRASE,
        source_label="fixture main payloads",
    )
    assert result.input_mode == inspector.MODE_PAYLOADS
    assert result.parsed_frame_count == 3
    assert "MAIN FRAME" in result.combined_fallback_text
    assert "AUTH FRAME" in result.combined_fallback_text
    assert result.document_json_text and "payload_codec" in result.document_json_text
    assert len(result.files) == 1
    assert "document" in _check_report(result)
    assert result.trust_diagnostic.code is None
    assert result.trust_diagnostic.message == "root backup signing key verified"


def test_inspect_shard_payloads_recovers_passphrase() -> None:
    payload_text = (
        _V1_1_FIXTURES_ROOT / "sharded_embedded" / "shard_payloads_threshold.txt"
    ).read_text(encoding="utf-8")

    result = inspector.inspect_pasted_text(
        payload_text,
        selected_mode=inspector.MODE_AUTO,
        passphrase=None,
        source_label="fixture shard payloads",
    )

    assert result.parsed_frame_count == 2
    assert len(result.recovered_secrets) == 1
    secret = result.recovered_secrets[0]
    assert secret.label == "passphrase"
    assert secret.status == "recoverable"
    assert _V1_1_PASSPHRASE in secret.detail_text


def test_collect_scan_files_recurses_directory() -> None:
    files = inspector._collect_scan_files([_V1_0_FIXTURES_ROOT / "file_no_shard" / "backup"])

    assert len(files) >= 2
    assert any(path.name == "qr_document.pdf" for path in files)
    assert all(path.suffix.lower() == ".pdf" for path in files)


@pytest.mark.slow
def test_combined_backup_and_shards_auto_decrypts_from_recovered_passphrase() -> None:
    scenario_root = _V1_1_FIXTURES_ROOT / "sharded_embedded"
    shard_paths = _backup_shards(scenario_root)
    payload_text, warnings = inspector._payload_text_from_scan_paths(
        [scenario_root / "backup" / "qr_document.pdf", *shard_paths[:2]]
    )

    assert warnings == []
    result = inspector.inspect_pasted_text(
        payload_text,
        selected_mode=inspector.MODE_AUTO,
        passphrase=None,
        source_label="fixture backup plus shards",
    )

    assert result.parsed_frame_count == 5
    assert [secret.status for secret in result.recovered_secrets] == ["recoverable"]
    assert result.document_json_text is not None
    assert len(result.files) >= 1
    assert "Decrypted via: recovered passphrase shards" in result.summary_text


def _inspect(*frames: Frame) -> inspector.InspectionResult:
    result = inspector.inspect_pasted_text(
        _payload_text_from_frames(frames),
        selected_mode=inspector.MODE_AUTO,
        passphrase=_EXTENSION_TEST_PASSPHRASE,
        source_label="document payloads",
    )
    _check_report(result)
    return result


_UNTRUSTED = "latest supplied recovery head could not be trusted: "


def _check_refusal(
    result: inspector.InspectionResult,
    message: str,
    *,
    stage: str,
    validated: int | None,
    code: str = "RECOVERY_HEAD_UNTRUSTED",
) -> None:
    assert result.document_json_text is None
    assert result.files == ()
    assert f"Document decode failed: {message}" in result.diagnostics_text
    assert "Trust status: refused" in result.trust_diagnostics_text
    assert f"Failure stage: {stage}" in result.trust_diagnostics_text
    head = "none" if validated is None else f"index={validated}"
    assert f"Validated head: {head}" in result.trust_diagnostics_text
    assert result.trust_diagnostic.code == code
    assert result.trust_diagnostic.details["validated_head_index"] == validated


def test_inspect_extension_payloads_require_root_backup_key() -> None:
    extension = _extension(
        "docs/notes.txt",
        b"extension-only file\n",
        1712666400,
        parent_doc_hash=b"\x10" * 32,
        root_doc_hash=b"\x20" * 32,
    )
    result = _inspect(*extension.signed(_ROOT_SEED))
    _check_refusal(
        result,
        _UNTRUSTED + "extension preview requires the root backup to validate the root signing key",
        stage="root_key_context",
        validated=None,
    )
    assert result.trust_diagnostic.details["latest_head_index"] == 1


@pytest.mark.parametrize("with_extension", [False, True])
def test_root_signing_key_mismatch_refuses_recovery(with_extension) -> None:
    root = _docs_root() if with_extension else _alpha_root()
    frames = root.signed(_OTHER_SEED)
    if with_extension:
        extension = _extension_of(root, "docs/root.txt", b"root!\n", 1712666401)
        frames += extension.signed(_ROOT_SEED)
    result = _inspect(*frames)
    _check_refusal(
        result,
        "embedded signing seed does not match the verified root AUTH signing key",
        stage="root_signing_key",
        validated=None,
        code="ROOT_SIGNING_KEY_MISMATCH",
    )
    if with_extension:
        assert result.trust_diagnostic.details["latest_head_index"] == 1


def test_chain_recovery_requires_verified_root_auth() -> None:
    root = _docs_root()
    extension = _extension_of(root, "docs/root.txt", b"root!\n", 1712666401)
    result = _inspect(*root.frames, *extension.signed(_ROOT_SEED))
    _check_refusal(
        result,
        _UNTRUSTED + "extension import recovery requires verified root AUTH",
        stage="auth",
        validated=None,
    )
    assert result.trust_diagnostic.details["latest_head_index"] == 1


def test_chain_recovery_without_the_reused_chunks_fails_closed() -> None:
    root = _alpha_root()
    extension = _extension_of(
        root,
        "docs/notes.txt",
        b"data that the root does not have\n",
        1712666400,
        reuses_chunk=True,
    )
    result = _inspect(*root.signed(_ROOT_SEED), *extension.signed(_ROOT_SEED))
    _check_refusal(
        result,
        _UNTRUSTED + "extension file references unresolved chunk_id: docs/notes.txt",
        stage="files",
        validated=0,
    )
    assert result.trust_diagnostic.details["latest_head_index"] == 1


def test_inspect_root_and_extension_payloads_reconstructs_latest_state() -> None:
    root = _alpha_root()
    extension = _extension_of(root, "beta.txt", b"extension-beta\n", 1712666402)
    result = _inspect(*root.signed(_ROOT_SEED), *extension.signed(_ROOT_SEED))
    assert "Decoded document kind: extension_chain" in result.summary_text
    assert {record.path for record in result.files} == {"alpha.txt", "beta.txt"}
    decoded = json.loads(result.document_json_text or "{}")
    assert decoded["kind"] == "extension_chain"
    assert decoded["root"]["auth_status"] == "verified"
    assert decoded["root"]["root_signing_key_verified"]
    assert decoded["latest_state"]["file_count"] == 2
    trust = result.trust_diagnostic
    assert trust.code is None
    assert trust.message == "latest supplied recovery head trusted"
    assert trust.details["validated_head_index"] == 1
    assert trust.details["validated_head_auth_status"] == "verified"
    assert trust.details["validated_head_root_signing_key_verified"] is True
    assert "Signing key: derived from the root backup" in result.trust_diagnostics_text
    assert (
        "Extension signatures: verified against the root key for 1 extension(s)"
        in result.trust_diagnostics_text
    )


def test_chain_recovery_extension_signing_key_mismatch_fails_closed() -> None:
    root = _alpha_root()
    extension = _extension_of(root, "beta.txt", b"extension-beta\n", 1712666402)
    result = _inspect(*root.signed(_ROOT_SEED), *extension.signed(_OTHER_SEED))
    _check_refusal(
        result,
        _UNTRUSTED + "extension AUTH signing key does not match root signing key",
        stage="auth",
        validated=0,
    )
    assert result.trust_diagnostic.details["latest_head_index"] == 1


def test_inspect_valid_root_and_bad_extension_refuses_partial_recovery() -> None:
    bad_extension = _encrypted(b"not-an-extension-document")
    result = _inspect(*_alpha_root().signed(_ROOT_SEED), *bad_extension.signed(_ROOT_SEED))
    _check_refusal(
        result,
        _UNTRUSTED + "some decoded documents failed reassembly or document decoding; "
        "refusing partial recovery",
        stage="decode",
        validated=0,
    )


def test_build_batch_report_includes_success_and_error_entries() -> None:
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

    assert "/tmp/good.pdf" in text
    assert "ERROR - scan failed" in text
    assert len(decoded["entries"]) == 2


def test_auto_input_decodes_each_payload_once():
    frames = [Frame(1, FrameType.MAIN_DOCUMENT, b"D" * 8, index, 3, b"data") for index in range(3)]
    text = "\n".join(str(encode_qr_payload(encode_frame(frame))) for frame in frames)
    with mock.patch.object(frame_inputs, "decode_frame", wraps=frame_inputs.decode_frame) as decode:
        mode, parsed = _parse_text_to_frames(text, selected_mode=MODE_AUTO)
    assert mode == "payload"
    assert parsed == frames
    assert decode.call_count == len(frames)
