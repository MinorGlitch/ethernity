"""Standalone backups and recovery quorums publish only after complete validation."""

from pathlib import Path
from unittest import mock

import pypdfium2 as pdfium
import pytest

from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.crypto import sharding
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.framing import FrameType
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import rebuild
from ethernity.jobs.shared import backup as execution, events
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.file_inputs import InputFile
from ethernity.jobs.shared.recovery.frame_inputs import frames_from_scan
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.qr.codec import QrConfig
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import DocumentOrigin

_CONFIG = AppConfig(
    design_name="sentinel", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=1024
)


def _create_backup(path: Path, *, sealed: bool = False, sharded: bool = False) -> BackupResult:
    return execution.run_backup(
        input_files=[InputFile(None, "hello.txt", b"paper-first backup", 0)],
        output_dir=str(path),
        plan=DocumentPlan(
            sealed=sealed,
            sharding=ShardingConfig(2, 3) if sharded else None,
            signing_seed_mode=SigningSeedMode.SHARDED if sharded else SigningSeedMode.EMBEDDED,
        ),
        passphrase="test passphrase",
        config=_CONFIG,
        render_origin=DocumentOrigin(kind="root_backup"),
    )


@pytest.fixture(scope="module")
def plain_backup(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, BackupResult]:
    """The folder it was made in, and one backup that prints its passphrase. Nothing changes it."""
    folder = tmp_path_factory.mktemp("plain")
    return folder, _create_backup(folder)


@pytest.fixture(scope="module")
def sharded_backup(tmp_path_factory: pytest.TempPathFactory) -> BackupResult:
    return _create_backup(tmp_path_factory.mktemp("sharded"), sharded=True)


def _backup_identity(result):
    output = result.qr_path.parent
    expected = {result.qr_path, result.recovery_path}
    if result.kit_index_path is not None:
        expected.add(result.kit_index_path)
    assert set(output.iterdir()) == expected
    frames = frames_from_scan([str(output)])
    ciphertext = reassemble_payload(
        [frame for frame in frames if frame.frame_type == FrameType.MAIN_DOCUMENT]
    )
    _, root_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    assert result.doc_hash == root_hash
    auth = execution.signing_module.decode_auth_payload(
        next(frame.data for frame in frames if frame.frame_type == FrameType.AUTH)
    )
    return root_hash, auth.sign_pub


@pytest.mark.parametrize("stage", (events.Phase.RENDER, events.Phase.VERIFY, events.Phase.SAVE))
def test_cancelled_backup_never_publishes_and_removes_staging(
    tmp_path: Path, stage: events.Phase
) -> None:
    control = ExecutionControl()
    rejected = []

    def cancel_at_stage(event: events.Event) -> None:
        if event is stage:
            rejected.append(not control.request_cancel())

    destination = tmp_path / "backup-parent"
    with execution_session(control), events.event_session(cancel_at_stage):
        if stage is events.Phase.SAVE:
            result = _create_backup(destination)
            assert result.qr_path.is_file()
            assert rejected == [True]
        else:
            with pytest.raises(OperationCancelled):
                _create_backup(destination)
            assert list(destination.iterdir()) == []
            assert rejected == [False]


def test_cancelled_rebuild_removes_staged_pages_and_preserves_every_existing_file(
    tmp_path: Path, plain_backup: tuple[Path, BackupResult]
) -> None:
    _, original = plain_backup
    assert original.doc_hash is not None
    destination = tmp_path / "rebuilt"
    previous = destination / "previous"
    previous.mkdir(parents=True)
    (previous / "keep.txt").write_bytes(b"old backup")
    request = RebuildRequest(
        inputs=RecoveryInputs(source_paths=[original.qr_path], passphrase="test passphrase"),
        expected_head_doc_hash=original.doc_hash.hex(),
        output_dir=destination,
        allow_printed_passphrase=True,
    )
    control = ExecutionControl()

    def tree():
        return {
            path.relative_to(destination): path.read_bytes() if path.is_file() else None
            for path in destination.rglob("*")
        }

    def stop_after_first_document(event: events.Event) -> None:
        if isinstance(event, events.DocumentDone) and event.kind == "backup":
            assert any(destination.rglob("*.pdf"))
            assert control.request_cancel()

    before = tree()
    with (
        execution_session(control),
        events.event_session(stop_after_first_document),
        pytest.raises(OperationCancelled),
    ):
        rebuild(request)
    assert control.cancel_requested
    assert tree() == before


@pytest.mark.parametrize("sealed", (False, True))
def test_create_and_rebuild_publish_only_backup_documents(
    tmp_path: Path, plain_backup: tuple[Path, BackupResult], sealed: bool
) -> None:
    if sealed:
        folder = tmp_path / "original"
        original = _create_backup(folder, sealed=True)
    else:
        folder, original = plain_backup
    assert original.qr_path.parent == folder / f"backup-{original.doc_id.hex()}"
    first = _backup_identity(original)
    result = rebuild(
        RebuildRequest(
            inputs=RecoveryInputs(source_paths=[original.qr_path], passphrase="test passphrase"),
            allow_printed_passphrase=True,
            output_dir=tmp_path / "rebuilt",
            expected_head_doc_hash=first[0].hex(),
        )
    )
    rebuilt = result.backup
    assert rebuilt.qr_path.parent == tmp_path / "rebuilt" / f"backup-{rebuilt.doc_id.hex()}"
    second = _backup_identity(rebuilt)
    assert original.documents
    assert rebuilt.documents
    assert first[0] != second[0]
    assert result.signing_key_preserved is (not sealed)
    if sealed:
        assert first[1] != second[1]
    else:
        assert first[1] == second[1]


def test_both_sets_of_shards_are_published(sharded_backup: BackupResult) -> None:
    assert len(sharded_backup.shard_paths) == len(sharded_backup.signing_key_shard_paths) == 3
    assert all(path.is_file() for path in sharded_backup.recovery_check_paths)


@pytest.mark.parametrize("sharded", (False, True))
def test_kit_index_says_whether_the_recovery_document_prints_the_passphrase(
    plain_backup: tuple[Path, BackupResult],
    sharded_backup: BackupResult,
    sharded: bool,
) -> None:
    result = sharded_backup if sharded else plain_backup[1]
    assert result.kit_index_path is not None
    index, recovery = (
        " ".join(_page_text(path).split()) for path in (result.kit_index_path, result.recovery_path)
    )

    assert ("test passphrase" in recovery) is not sharded
    assert "Encrypted files as text" in index
    assert ("Encrypted files as text, and the passphrase" in index) is not sharded


def _page_text(path: Path) -> str:
    with pdfium.PdfDocument(path) as document:
        return document[0].get_textpage().get_text_range()


@pytest.mark.parametrize(
    ("operation", "wrong", "reason"),
    [
        ("scan_qr_payloads", [], "exactly one shard QR"),
        ("recover_passphrase", "wrong secret", "does not recover the backup passphrase"),
        ("recover_signing_seed", bytes(32), "does not recover the backup signing seed"),
    ],
)
def test_staged_carrier_failure_prevents_publication(
    tmp_path: Path, operation, wrong, reason
) -> None:
    output = tmp_path / "failed"
    target = execution if operation == "scan_qr_payloads" else sharding
    with (
        mock.patch.object(target, operation, return_value=wrong),
        pytest.raises(ValueError, match=reason),
    ):
        _create_backup(output, sharded=True)
    assert list(output.iterdir()) == []


def test_invalid_recovery_document_prevents_publication(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "failed"
    validate = execution.validate_rendered_pdf_document

    def reject_document(*args, **kwargs):
        if kwargs["inputs"].doc_type == "recovery":
            raise RenderValidationError("invalid recovery fallback")
        return validate(*args, **kwargs)

    monkeypatch.setattr(execution, "validate_rendered_pdf_document", reject_document)
    with pytest.raises(RenderValidationError, match="invalid recovery fallback"):
        _create_backup(output)
    assert list(output.iterdir()) == []
