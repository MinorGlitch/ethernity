from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import pytest

from ethernity.app.desk.execution import recovery_check
from ethernity.app.desk.execution.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryPassphraseRefused,
    GeneratedRecoveryPassphraseRequired,
    check_generated_recovery,
)
from ethernity.core.execution_control import OperationCancelled
from ethernity.crypto.sharding import decode_shard_payload, encode_shard_payload
from ethernity.crypto.signing import decode_auth_payload, encode_auth_payload
from ethernity.encoding.framing import Frame
from ethernity.jobs.shared.recovery import frame_inputs, keys, root_selection
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_payloads
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.planning import RecoveryPlan
from ethernity.jobs.shared.recovery.service import RestoreResult
from ethernity.jobs.shared.recovery.session import RecoverySession
from tests.support.backups import FILES, PASSPHRASE, small_backup

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture(scope="module")
def signed_frames() -> tuple[tuple[Frame, ...], tuple[Frame, ...], Frame]:
    backup = small_backup()
    return backup.signed, backup.sheets(), backup.signing_sheets(total=3)[0]


@pytest.fixture
def temporary_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Path]]:
    paths: list[Path] = []

    def temporary_directory(*, prefix: str) -> TemporaryDirectory[str]:
        directory = TemporaryDirectory(prefix=prefix, dir=tmp_path)
        paths.append(Path(directory.name))
        return directory

    monkeypatch.setattr(recovery_check, "TemporaryDirectory", temporary_directory)
    yield paths
    for path in paths:
        assert not path.exists(), f"Recovery storage left behind at {path}"


@pytest.fixture
def document() -> GeneratedRecoveryCheckRequest:
    return GeneratedRecoveryCheckRequest(documents=(Path("document.pdf"),))


def _scan_frames(monkeypatch: pytest.MonkeyPatch, frames: tuple[Frame, ...]) -> None:
    monkeypatch.setattr(frame_inputs, "frames_from_scan", lambda paths: list(frames))


def test_generated_check_recovers_using_only_minimum_quorum_and_removes_plaintext(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks
) -> None:
    main, sheets, signing_sheet = signed_frames
    _scan_frames(monkeypatch, (*main, sheets[2], *sheets, signing_sheet))
    recover = mock.Mock(wraps=recovery_check.execute_recover_plan)
    monkeypatch.setattr(recovery_check, "execute_recover_plan", recover)
    result = check_generated_recovery(
        GeneratedRecoveryCheckRequest(
            documents=(Path("arbitrary-name.pdf"),), passphrase="wrong cached phrase"
        )
    )

    assert dict(result.files) == {name: len(data) for name, data in FILES.items()}
    assert result.file_count == len(FILES)
    assert result.total_bytes == sum(map(len, FILES.values()))
    assert result.recovery_sheet_count == 2
    recover.assert_called_once()
    plan = recover.call_args.args[0]
    assert plan.shard_frames == sheets[:2]
    assert plan.passphrase == PASSPHRASE
    assert (*plan.main_frames, *plan.auth_frames) == main
    assert temporary_checks


def test_generated_check_requires_deliberate_passphrase_when_no_sheets_are_supplied(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, _, signing_sheet = signed_frames
    _scan_frames(monkeypatch, (*main, signing_sheet))

    with pytest.raises(GeneratedRecoveryPassphraseRequired, match="printed"):
        check_generated_recovery(document)

    assert not temporary_checks
    result = check_generated_recovery(replace(document, passphrase=PASSPHRASE))
    assert result.file_count == len(FILES)
    assert result.recovery_sheet_count == 0


def test_generated_check_rejects_under_quorum_even_when_a_cached_phrase_is_available(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, sheets, _ = signed_frames
    _scan_frames(monkeypatch, (*main, sheets[0]))

    with pytest.raises(ValueError, match="at least 2"):
        check_generated_recovery(replace(document, passphrase=PASSPHRASE))

    assert not temporary_checks


def test_printed_check_rejects_another_valid_backup_and_removes_temporary_storage(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks
) -> None:
    main, sheets, _ = signed_frames
    _scan_frames(monkeypatch, (*main, *sheets))

    with pytest.raises(ValueError, match="does not match expected head"):
        check_generated_recovery(
            GeneratedRecoveryCheckRequest(
                documents=(Path("photographed-backup.png"), Path("photographed-sheets.png")),
                expected_head_doc_hash="99" * 32,
            )
        )

    assert temporary_checks


def test_generated_check_rejects_tampered_extra_sheet_before_choosing_a_quorum(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, sheets, _ = signed_frames
    payload = decode_shard_payload(sheets[2].data)
    invalid = replace(payload, signature=bytes([payload.signature[0] ^ 1]) + payload.signature[1:])
    _scan_frames(
        monkeypatch, (*main, *sheets[:2], replace(sheets[2], data=encode_shard_payload(invalid)))
    )

    with pytest.raises(ValueError, match="invalid shard signature"):
        check_generated_recovery(document)

    assert not temporary_checks


def test_generated_check_rejects_authentication_failure_instead_of_prompting_for_passphrase(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, _, _ = signed_frames
    payload = decode_auth_payload(main[-1].data)
    invalid_signature = bytes([payload.signature[0] ^ 1]) + payload.signature[1:]
    tampered_auth = replace(
        main[-1],
        data=encode_auth_payload(
            payload.doc_hash, sign_pub=payload.sign_pub, signature=invalid_signature
        ),
    )
    _scan_frames(monkeypatch, (*main[:-1], tampered_auth))

    with pytest.raises(ValueError, match="invalid auth signature"):
        check_generated_recovery(document)

    assert not temporary_checks


@pytest.mark.parametrize("error", [ValueError("failed file validation"), OperationCancelled()])
def test_generated_check_removes_partial_plaintext_when_recovery_does_not_finish(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document, error
) -> None:
    main, sheets, _ = signed_frames
    _scan_frames(monkeypatch, (*main, *sheets))

    def fail_after_write(request: RecoveryPlan, **options):
        assert request.output_path is not None
        Path(request.output_path).write_bytes(b"partial recovered plaintext")
        raise error

    monkeypatch.setattr(recovery_check, "execute_recover_plan", fail_after_write)
    with pytest.raises(type(error)) as raised:
        check_generated_recovery(document)
    assert raised.value is error
    assert temporary_checks


def test_generated_check_preserves_root_and_update_ancestry_from_payload_inputs(
    monkeypatch: pytest.MonkeyPatch, temporary_checks, tmp_path: Path
) -> None:
    chain = _FIXTURES / "v1_2/extension_golden/raw/large_raw_two_extension_chain"
    snapshot = json.loads((chain / "snapshot.json").read_text(encoding="utf-8"))
    new_frames = tuple(frames_from_payloads(str(chain / "extension_02_payloads.txt")))
    _scan_frames(monkeypatch, new_frames)
    earlier = tmp_path / "earlier.txt"
    earlier.write_text(
        "\n".join(
            (chain / file).read_text(encoding="utf-8")
            for file in ("root_payloads.txt", "extension_01_payloads.txt")
        ),
        encoding="utf-8",
    )
    original_contents = earlier.read_bytes()

    result = check_generated_recovery(
        GeneratedRecoveryCheckRequest(
            documents=(Path("new-update.pdf"),),
            base_inputs=RecoveryInputs(
                payloads_file=earlier,
                recovery_payload_files=[chain / "root_shard_payloads_threshold.txt"],
            ),
            expected_head_doc_hash=snapshot["extension_doc_hashes"]["extension_02"],
        )
    )

    assert result.file_count == 3
    assert result.total_bytes == 40960 + 20480 + 28672
    assert result.recovery_sheet_count == 2
    assert list(tmp_path.iterdir()) == [earlier]
    assert earlier.read_bytes() == original_contents


def test_generated_check_requires_document_paths(temporary_checks) -> None:
    with pytest.raises(ValueError, match="Choose backup documents"):
        check_generated_recovery(GeneratedRecoveryCheckRequest(documents=()))

    assert not temporary_checks


def test_generated_check_cleans_temporary_storage_after_wrong_passphrase(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, _, _ = signed_frames
    _scan_frames(monkeypatch, main)

    with pytest.raises(GeneratedRecoveryPassphraseRefused, match="^decryption failed$"):
        check_generated_recovery(replace(document, passphrase="incorrect phrase"))

    assert temporary_checks


def test_generated_check_rejects_empty_recovery_results_and_removes_temporary_storage(
    monkeypatch: pytest.MonkeyPatch, signed_frames, temporary_checks, document
) -> None:
    main, sheets, _ = signed_frames
    _scan_frames(monkeypatch, (*main, *sheets))
    monkeypatch.setattr(
        recovery_check,
        "execute_recover_plan",
        lambda request, **options: RestoreResult(
            output_paths=(), trust_basis="internally_consistent"
        ),
    )

    with pytest.raises(ValueError, match="No files were recovered"):
        check_generated_recovery(document)

    assert temporary_checks


def test_prompt_retry_reuses_scanning_and_authentication_with_a_fresh_check_session(
    temporary_checks, document
) -> None:
    fixture = _FIXTURES / "v1_0/golden/raw/file_no_shard"
    main = frames_from_payloads(str(fixture / "main_payloads.txt"))
    snapshot = json.loads((fixture / "snapshot.json").read_text(encoding="utf-8"))
    session = RecoverySession()
    with (
        mock.patch.object(frame_inputs, "frames_from_scan", return_value=main) as scan,
        mock.patch.object(
            root_selection,
            "import_recovery_documents",
            wraps=root_selection.import_recovery_documents,
        ) as imports,
        mock.patch.object(keys, "verify_auth", wraps=keys.verify_auth) as auth,
    ):
        with pytest.raises(GeneratedRecoveryPassphraseRequired):
            check_generated_recovery(document, session=session)
        result = check_generated_recovery(
            replace(document, passphrase=snapshot["passphrase"]), session=session
        )
        [file] = snapshot["manifest_projection"]["files"]
        assert result.files == ((file["path"], file["size"]),)
        assert result.file_count == 1
        assert result.total_bytes == file["size"]
        assert scan.call_count == 1
        assert imports.call_count == 1
        assert auth.call_count == 1
    assert temporary_checks


def test_generated_check_recovers_renamed_frozen_pdfs_and_keeps_sources_unchanged(
    tmp_path: Path, temporary_checks
) -> None:
    fixture = _FIXTURES / "v1_0/golden/base64/sharded_embedded"
    snapshot = json.loads((fixture / "snapshot.json").read_text(encoding="utf-8"))
    source_paths = [
        fixture / "backup/qr_document.pdf",
        *sorted((fixture / "backup").glob("shard-*.pdf")),
    ]
    supplied: list[Path] = []
    for index, source in enumerate(source_paths):
        renamed = tmp_path / f"page-{index}.pdf"
        shutil.copyfile(source, renamed)
        supplied.append(renamed)
    original_hashes = [hashlib.sha256(path.read_bytes()).digest() for path in supplied]

    result = check_generated_recovery(GeneratedRecoveryCheckRequest(documents=tuple(supplied)))

    assert result.file_count == len(snapshot["manifest_projection"]["files"])
    assert result.total_bytes == sum(
        entry["size"] for entry in snapshot["manifest_projection"]["files"]
    )
    assert result.recovery_sheet_count == 2
    assert [hashlib.sha256(path.read_bytes()).digest() for path in supplied] == original_hashes
    assert temporary_checks
    assert set(tmp_path.iterdir()) == set(supplied)
