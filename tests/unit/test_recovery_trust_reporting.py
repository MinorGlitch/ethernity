from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.crypto.document_identity import doc_hash_from_ciphertext
from ethernity.formats.document_codec import build_manifest_and_payload, encode_backup_document
from ethernity.formats.manifest import BackupFile
from ethernity.jobs.shared.recovery.service import execute_recover_plan
from ethernity.jobs.shared.recovery.source_state import recovery_source_fields
from tests.support.backups import encrypt_quickly, recovery_plan


@pytest.mark.parametrize(
    ("sealed", "pinned", "authenticated", "expected_basis", "key_verified"),
    [
        (False, True, True, "matched_expected_head", True),
        (True, True, True, "matched_expected_head", False),
        (False, False, True, "internally_consistent", False),
        (True, False, True, "internally_consistent", False),
        (False, True, False, "unauthenticated", False),
    ],
)
def test_root_recovery_reports_only_the_trust_established_by_verification(
    tmp_path: Path,
    sealed: bool,
    pinned: bool,
    authenticated: bool,
    expected_basis: str,
    key_verified: bool,
) -> None:
    seed = b"s" * 32
    manifest, payload = build_manifest_and_payload(
        [BackupFile(path="secret.txt", data=b"recover me", mtime=1)],
        sealed=sealed,
        signing_seed=None if sealed else seed,
        input_origin="file",
        input_roots=[],
    )
    passphrase = "trust-reporting-test"
    ciphertext = encrypt_quickly(encode_backup_document(payload, manifest), passphrase)
    unsigned = {"auth_payload": None, "auth_status": "skipped", "allow_unsigned": True}
    plan = recovery_plan(
        ciphertext,
        passphrase=passphrase,
        signing_seed=seed,
        output_path=str(tmp_path / "restored.txt"),
        expected_head_doc_hash=doc_hash_from_ciphertext(ciphertext).hex() if pinned else None,
        source=recovery_source_fields("Backup documents", "trusted record test", (), ()),
        **({} if authenticated else unsigned),
    )

    result = execute_recover_plan(plan)

    assert result.output_paths[0].read_bytes() == b"recover me"
    assert result.files == (("secret.txt", len(b"recover me")),)
    assert result.trust_basis == expected_basis
    assert result.signing_key_verified is key_verified
