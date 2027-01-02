"""Combinations of request options, warnings and deferred choices before execution."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ethernity.encoding.framing import DOC_ID_LEN, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest, check_kit
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import frame


def _fallback_text_frame() -> str:
    return encode_zbase32(encode_frame(frame(doc_id=b"\x11" * DOC_ID_LEN)))


def test_a_count_below_the_threshold_is_accepted_only_for_passphrase_recovery() -> None:
    state = BackupRequest(recovery_method="single_phrase", shard_count=0)

    assert state.facts().recovery is None
    with pytest.raises(ValidationError, match="count must be at least the threshold"):
        BackupRequest(recovery_method="custom_shards", shard_count=0)
    with pytest.raises(ValidationError, match="count must be at least the threshold"):
        BackupRequest(recovery_method="custom_shards", shard_threshold=3, shard_count=2)
    with pytest.raises(ValidationError, match="count must be at least 1"):
        BackupRequest(recovery_method="single_phrase", shard_count=-1)


def test_backup_task_exposes_and_validates_advanced_signing_key_options() -> None:
    state = BackupRequest(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("backup-out"),
        signing_key_mode="sharded",
        signing_key_shard_threshold=3,
        signing_key_shard_count=5,
        passphrase_words=18,
        base_dir=Path("."),
        qr_chunk_size=384,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["BACKUP_CUSTOM_QR_DENSITY"]
    assert state.facts().signing_recovery == SheetQuorum(3, 5)


def test_print_kit_task_is_ready_with_default_output() -> None:
    state = KitRequest()

    assert check_kit(state) is None
    assert str(state.output_path) == "recovery_kit_qr.pdf"


def test_add_files_task_rejects_removed_folder_identity_field() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AddFilesRequest(backup_folder=Path("backup-out"))


def test_a_refused_add_files_task_does_not_repeat_what_it_was_given() -> None:
    with pytest.raises(ValidationError) as refused:
        AddFilesRequest(inputs=RecoveryInputs(passphrase="s3cret"), recovery_threshold=4)

    assert "s3cret" not in str(refused.value)


@pytest.mark.parametrize(
    "source",
    [
        {"source_paths": [Path("renamed.pdf")]},
        {"recovery_text_file": Path("transcribed.txt")},
        {"payloads_file": Path("collected-payloads.txt")},
    ],
)
def test_add_files_requires_freshness_for_every_document_source(source) -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(passphrase="secret", **source),
        input_paths=[Path("new-file.txt")],
        output_dir=Path("update-out"),
    )

    assert [issue.code for issue in state.issues()] == ["ADD_FILES_HEAD_TRUST_REQUIRED"]

    state.allow_stale_head = True
    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["ADD_FILES_STALE_SOURCE_ACCEPTED"]
    assert state.resolved_output_dir() == Path("update-out")
    assert state.new_files == (Path("new-file.txt"),)

    state.allow_stale_head = False
    state.expected_head_doc_hash = "ab" * 32
    assert state.issues() == ()


def test_add_files_automatic_destination_is_deferred_until_verified_review() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("documents")], passphrase="secret"),
        input_paths=[Path("new-file.txt")],
        allow_stale_head=True,
    )

    assert state.issues() == ()
    assert state.resolved_output_dir() is None
    assert state.output_dir is None


def test_add_files_task_preserves_mixed_document_carriers() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(
            source_paths=[Path("renamed-root.pdf"), Path("scanned-update.png")],
            recovery_text=_fallback_text_frame(),
            recovery_text_file=Path("transcribed.txt"),
            payloads_file=Path("payloads.txt"),
            passphrase="secret",
        ),
        input_paths=[Path("new-file.txt")],
        output_dir=Path("update-out"),
        expected_head_doc_hash="ab" * 32,
    )

    assert state.issues() == ()
    source = state.source_selection()
    assert source is not None and source.source_kind == "recovery_inputs"
    assert source.inputs.source_paths == [Path("renamed-root.pdf"), Path("scanned-update.png")]
    assert len(source.inputs.parsed_recovery_text().require_frames()) == 1
    assert source.inputs.recovery_text_file == Path("transcribed.txt")
    assert source.inputs.payloads_file == Path("payloads.txt")


def test_add_files_task_exposes_advanced_update_options() -> None:
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("backup-out")], passphrase="secret"),
        output_dir=Path("update-out"),
        input_paths=[Path("new-file.txt")],
        base_dir=Path("."),
        expected_head_doc_hash="ab" * 32,
        qr_chunk_size=384,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == ["ADD_FILES_CUSTOM_QR_DENSITY"]
    assert state.new_sheets is None
    assert state.resolved_base_dir() == Path(".")


def test_add_files_task_rejects_invalid_recovery_sheet_quorum() -> None:
    with pytest.raises(ValidationError):
        AddFilesRequest(
            create_recovery_sheets=True,
            recovery_threshold=4,
            recovery_sheet_count=3,
        )


def test_rebuild_checks_folder_freshness_and_signatures() -> None:
    state = RebuildRequest(
        inputs=RecoveryInputs(passphrase="secret"),
        backup_folder=Path("renamed-documents"),
        output_dir=Path("rebuilt"),
    )

    assert [issue.code for issue in state.issues()] == ["REBUILD_HEAD_TRUST_REQUIRED"]

    state.expected_head_doc_hash = "ab" * 32
    assert state.issues() == ()
    state.expected_head_doc_hash = None
    state.allow_stale_head = True
    assert state.issues() == ()

    state.inputs.auth_payloads_file = Path("auth-payloads.json")
    state.qr_chunk_size = 384
    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == [
        "REBUILD_STALE_SOURCE_ACCEPTED",
        "REBUILD_CUSTOM_QR_DENSITY",
    ]
    source = state.source_selection()
    assert source is not None
    assert source.source_kind == "backup_folder"
    assert source.inputs.source_paths == [Path("renamed-documents")]
    assert source.inputs.auth_text_file is None
    assert source.inputs.auth_payloads_file == Path("auth-payloads.json")

    state.inputs.auth_text_file = Path("auth.txt")
    assert [issue.code for issue in state.issues()] == ["REBUILD_SIGNATURE_SOURCE_CONFLICT"]


def test_replace_recovery_docs_task_ready_with_scan_passphrase_and_output() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(source_paths=[Path("scans")], passphrase="secret"),
        output_dir=Path("replacement-docs"),
        allow_stale_head=True,
    )

    assert state.issues() == ()
    assert [warning.code for warning in state.warnings()] == [
        "REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED",
        "REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF",
    ]
    assert (state.recovery_threshold, state.recovery_document_count) == (2, 3)
    assert state.create_passphrase_recovery
    assert not state.makes_signing_key_sheets


def test_replace_recovery_docs_signing_key_count_enables_signing_key_replacements() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=Path("main_payloads.txt"),
            recovery_payload_files=[Path("recovery_payloads.txt")],
        ),
        signing_key_recovery_payload_files=[Path("signing_payloads.txt")],
        output_dir=Path("replacement-docs"),
        create_passphrase_recovery=False,
        signing_key_replacement_count=1,
    )

    assert state.issues() == ()
    assert state.makes_signing_key_sheets


def test_replace_recovery_docs_uses_the_chosen_signing_key_quorum() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(
            payloads_file=Path("main_payloads.txt"),
            recovery_payload_files=[Path("recovery_payloads.txt")],
        ),
        output_dir=Path("replacement-docs"),
        create_signing_key_recovery=True,
        signing_key_recovery_threshold=3,
        signing_key_recovery_count=5,
    )

    assert state.issues() == ()
    assert state.makes_signing_key_sheets
    assert state.signing_key_recovery_quorum() == (3, 5)


@pytest.mark.parametrize(
    "request_type,field",
    [
        (KitRequest, "chunk_size"),
        (AddFilesRequest, "qr_chunk_size"),
        (RebuildRequest, "qr_chunk_size"),
    ],
)
def test_zero_chunk_size_is_invalid(request_type, field):
    with pytest.raises(ValidationError):
        request_type(**{field: 0})
