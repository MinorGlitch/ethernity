from __future__ import annotations

import copy
from pathlib import Path

import pytest
from hypothesis import example, given, settings, strategies as st
from pydantic import ValidationError

from ethernity.config import get_config_snapshot
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupDestination, BackupTaskState
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.presentation.builder import build_task_presentation
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.saved_defaults import with_saved_defaults
from ethernity.tasks.settings import SettingsTaskState
from ethernity.workflows.execution import prepare_backup


def _fallback_text_frame(frame_type: FrameType = FrameType.MAIN_DOCUMENT) -> str:
    frame = Frame(
        version=1,
        frame_type=frame_type,
        doc_id=b"\x11" * DOC_ID_LEN,
        index=0,
        total=1,
        data=b"payload",
    )
    return encode_zbase32(encode_frame(frame))


@pytest.mark.parametrize(
    "state_type",
    [
        BackupTaskState,
        RestoreTaskState,
        AddFilesTaskState,
        RebuildTaskState,
        ReplaceRecoveryDocsTaskState,
        PrintKitTaskState,
        SettingsTaskState,
    ],
)
def test_user_facing_task_states_reject_unknown_fields(state_type) -> None:
    with pytest.raises(ValidationError) as exc_info:
        state_type(made_up_feature=True)

    assert "extra_forbidden" in str(exc_info.value)


def test_backup_task_reports_missing_required_sections() -> None:
    state = BackupTaskState()

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "BACKUP_FILES_REQUIRED",
    ]
    assert [(section.key, section.status) for section in validation.sections] == [
        ("files", "missing"),
        ("recovery", "ready"),
        ("print", "ready"),
        ("output", "ready"),
        ("advanced", "optional"),
    ]
    output_section = next(section for section in validation.sections if section.key == "output")
    assert output_section.summary == "backup-<id>"


def test_backup_task_preview_uses_beginner_language() -> None:
    state = BackupTaskState(input_paths=[Path("secrets.txt")], output_dir=Path("backup-out"))

    preview = state.preview()

    assert preview.title == "Documents to create"
    assert [item.label for item in preview.items] == [
        "Backup pages",
        "Recovery guide",
        "3 recovery sheets",
        "Document inventory",
        "Print setup",
    ]
    assert preview.warnings == ()
    assert state.validate_task().ready


def test_backup_task_presentation_owns_workspace_and_outcome_copy() -> None:
    state = BackupTaskState()
    validation = state.validate_task()
    presentation = build_task_presentation(
        task_key="backup",
        title="Create a backup",
        state=state,
        validation=validation,
        preview=state.preview(),
        primary_label="Review backup",
        diagnostics_available=state.diagnostics_available(),
    )

    assert [group.key for group in presentation.workspace_groups] == [
        "files",
        "print",
        "documents",
        "recovery",
        "destination",
        "advanced",
    ]
    assert presentation.workspace_groups[0].empty_label == "No files selected."
    assert [issue.code for issue in presentation.summary.blockers] == [
        "BACKUP_FILES_REQUIRED",
    ]
    assert presentation.summary.warnings == ()
    assert [item.label for item in presentation.summary.items] == [
        "Backup pages",
        "Recovery guide",
        "3 recovery sheets",
        "Document inventory",
        "Print setup",
    ]
    assert not presentation.primary_action.enabled
    assert presentation.primary_action.label == "Review backup"


def test_ready_backup_task_presentation_enables_review_without_blockers() -> None:
    state = BackupTaskState(input_paths=[Path("secrets.txt")], output_dir=Path("backup-out"))
    validation = state.validate_task()
    presentation = build_task_presentation(
        task_key="backup",
        title="Create a backup",
        state=state,
        validation=validation,
        preview=state.preview(),
        primary_label="Review backup",
        diagnostics_available=state.diagnostics_available(),
    )

    assert presentation.primary_action.enabled
    assert presentation.summary.blockers == ()
    assert presentation.workspace_groups[0].values[0].value == "secrets.txt"


def test_task_presentations_only_build_workspace_groups_rendered_outside_guided_steps() -> None:
    cases = [
        (
            "backup",
            "Create a backup",
            BackupTaskState(),
            ("files", "print", "documents", "recovery", "destination", "advanced"),
        ),
        (
            "restore",
            "Restore files",
            RestoreTaskState(),
            ("authentication",),
        ),
        (
            "add_files",
            "Add files to a backup",
            AddFilesTaskState(),
            ("advanced",),
        ),
        (
            "rebuild",
            "Rebuild a backup",
            RebuildTaskState(),
            ("advanced",),
        ),
        (
            "replace_recovery_docs",
            "Replace recovery documents",
            ReplaceRecoveryDocsTaskState(),
            ("signing-key-recovery",),
        ),
        (
            "kit",
            "Recovery kit",
            PrintKitTaskState(),
            ("variant", "output", "layout", "qr"),
        ),
    ]

    for task_key, title, state, expected_groups in cases:
        validation = state.validate_task()
        presentation = build_task_presentation(
            task_key=task_key,
            title=title,
            state=state,
            validation=validation,
            preview=state.preview(),
            primary_label=f"Review {task_key}",
            diagnostics_available=False,
        )

        assert [group.key for group in presentation.workspace_groups] == list(expected_groups)
        assert all(group.title for group in presentation.workspace_groups)
        assert all(group.kind for group in presentation.workspace_groups)


def test_backup_task_diagnostics_redact_sensitive_values(tmp_path) -> None:
    input_path = tmp_path / "secrets.txt"
    input_text = "hello backup internals"
    input_path.write_text(input_text, encoding="utf-8")
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").replace(
            "max_bytes = 1024", "max_bytes = 8"
        ),
        encoding="utf-8",
    )
    state = BackupTaskState(
        input_paths=[input_path],
        output_dir=tmp_path / "backup-out",
        passphrase="super secret",
        config_path=config_path,
    )

    diagnostics = state.diagnostics()
    block_titles = {block.title for block in diagnostics.blocks}
    secret_block = next(block for block in diagnostics.blocks if block.title == "Passphrase")
    manifest_block = next(
        block for block in diagnostics.blocks if block.title == "Backup metadata (JSON)"
    )
    metadata_block = next(
        block for block in diagnostics.blocks if block.title == "Backup metadata (CBOR)"
    )
    signing_seed_block = next(
        block for block in diagnostics.blocks if block.title == "Signing Private Key (hex)"
    )

    assert diagnostics.title == "Backup diagnostics"
    assert diagnostics.has_sensitive_values
    assert "<masked chars=" in secret_block.display_content(reveal_sensitive=False)
    assert secret_block.display_content(reveal_sensitive=True) == "Passphrase\nsuper secret"
    assert "Passphrase" in block_titles
    assert "Backup metadata (JSON)" in block_titles
    assert "Backup metadata (CBOR)" in block_titles
    assert "Input entries" in block_titles
    assert "File data (hex)" in block_titles
    assert "Backup document (hex)" in block_titles
    assert "File data (z-base-32)" in block_titles
    payload_preview = next(
        block for block in diagnostics.blocks if block.title == "File data (hex)"
    )
    assert f"|{input_text[:8]}|" in payload_preview.content
    assert "... truncated 14 bytes" in payload_preview.content
    assert "<masked bytes=" in manifest_block.display_content(reveal_sensitive=False)
    assert "<masked bytes=" not in manifest_block.display_content(reveal_sensitive=True)
    metadata_redacted = metadata_block.display_content(reveal_sensitive=False)
    metadata_revealed = metadata_block.display_content(reveal_sensitive=True)
    assert "manifest_cbor_bytes" in metadata_redacted
    assert '"cbor"' in metadata_redacted
    assert '"files"' in metadata_redacted
    assert '"seed": "<masked bytes=' in metadata_redacted
    assert '"seed": "<masked bytes=' not in metadata_revealed
    assert '"seed": "' in metadata_revealed
    assert "00000000" not in metadata_revealed
    assert signing_seed_block.display_content(reveal_sensitive=False).startswith("<masked bytes=")
    assert signing_seed_block.display_content(reveal_sensitive=True)


def test_backup_task_rejects_invalid_custom_shard_counts() -> None:
    with pytest.raises(ValidationError):
        BackupTaskState(recovery_method="custom_shards", shard_threshold=3, shard_count=2)


def test_backup_task_accepts_zero_count_only_for_passphrase_recovery() -> None:
    state = BackupTaskState(recovery_method="single_phrase", shard_count=0)

    args = state.to_backup_request()

    assert args.shard_threshold is None
    assert args.shard_count is None
    with pytest.raises(ValidationError, match="count must be at least the threshold"):
        BackupTaskState(recovery_method="custom_shards", shard_count=0)
    with pytest.raises(ValidationError, match="count must be at least 1"):
        BackupTaskState(recovery_method="single_phrase", shard_count=-1)


def test_backup_task_rejects_invalid_qr_chunk_size() -> None:
    with pytest.raises(ValidationError):
        BackupTaskState(qr_chunk_size=0)


def test_backup_task_exposes_and_validates_advanced_signing_key_options() -> None:
    state = BackupTaskState(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("backup-out"),
        signing_key_mode="sharded",
        signing_key_shard_threshold=3,
        signing_key_shard_count=5,
        passphrase_words=18,
        base_dir=Path("."),
        qr_chunk_size=384,
    )

    validation = state.validate_task()
    preview = state.preview()
    args = state.to_backup_request()

    assert validation.ready
    assert "5 key sheets; any 3 can recover the key" in validation.sections[-1].summary
    assert [item.label for item in preview.items] == [
        "Backup pages",
        "Recovery guide",
        "3 recovery sheets",
        "5 signing-key recovery sheets",
        "Document inventory",
        "Print setup",
        "QR density",
    ]
    assert args.signing_key_mode == "sharded"
    assert args.signing_key_shard_threshold == 3
    assert args.signing_key_shard_count == 5
    assert args.passphrase_words == 18
    assert args.base_dir == Path(".")
    assert args.qr_chunk_size == 384


def test_backup_task_rejects_unsupported_generated_passphrase_word_count() -> None:
    with pytest.raises(ValidationError):
        BackupTaskState(passphrase_words=8)


def test_backup_task_rejects_nonprintable_direct_passphrase_but_allows_sharding() -> None:
    with pytest.raises(ValueError, match="manually enterable printable text"):
        BackupTaskState(recovery_method="single_phrase", passphrase="alpha\nbeta")

    state = BackupTaskState(recovery_method="recommended_shards", passphrase="alpha\nbeta")

    assert state.passphrase == "alpha\nbeta"


def test_task_models_reject_quorum_counts_above_shamir_limit() -> None:
    with pytest.raises(ValidationError):
        BackupTaskState(shard_count=256)
    with pytest.raises(ValidationError):
        BackupTaskState(signing_key_shard_threshold=2, signing_key_shard_count=256)
    with pytest.raises(ValidationError):
        ReplaceRecoveryDocsTaskState(recovery_document_count=256)
    with pytest.raises(ValidationError):
        ReplaceRecoveryDocsTaskState(
            signing_key_recovery_threshold=2,
            signing_key_recovery_count=256,
        )


def test_backup_task_blocks_incompatible_signing_key_options() -> None:
    state = BackupTaskState(
        input_paths=[Path("secrets.txt")],
        output_dir=Path("backup-out"),
        recovery_method="single_phrase",
        signing_key_mode="sharded",
    )

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS"
    ]


def test_restore_task_reports_missing_required_sections() -> None:
    state = RestoreTaskState()

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "RESTORE_SOURCE_REQUIRED",
        "RESTORE_UNLOCK_REQUIRED",
        "RESTORE_OUTPUT_REQUIRED",
    ]
    assert [(section.key, section.status) for section in validation.sections] == [
        ("source", "missing"),
        ("unlock", "missing"),
        ("target", "ready"),
        ("output", "missing"),
    ]


def test_restore_task_ready_with_scans_passphrase_and_output() -> None:
    state = RestoreTaskState(
        source_paths=[Path("scans")],
        passphrase="secret",
        output_path=Path("recovered"),
    )

    validation = state.validate_task()
    preview = state.preview()

    assert validation.ready
    assert preview.title == "Files to restore"
    assert [item.label for item in preview.items] == [
        "Backup source",
        "Latest fingerprint",
        "Unlock",
        "Version",
        "Signature check",
        "Verification source",
    ]


def test_restore_task_exposes_unsigned_legacy_recovery_policy() -> None:
    state = RestoreTaskState(
        source_paths=[Path("scans")],
        passphrase="secret",
        output_path=Path("recovered"),
        allow_unsigned=True,
    )

    preview = state.preview()
    args = state.to_recovery_request()

    auth_item = next(item for item in preview.items if item.label == "Signature check")

    assert auth_item.detail == "Unsigned legacy backups allowed"
    assert args.allow_unsigned


def test_restore_task_exposes_signature_source_inputs() -> None:
    state = RestoreTaskState(
        source_paths=[Path("scans")],
        passphrase="secret",
        output_path=Path("recovered"),
        auth_text_file=Path("auth.txt"),
    )

    validation = state.validate_task()
    preview = state.preview()
    args = state.to_recovery_request()

    assert validation.ready
    assert next(item.detail for item in preview.items if item.label == "Verification source") == (
        "Signature text: auth.txt"
    )
    assert args.auth_text_file == Path("auth.txt")
    assert args.auth_payloads_file is None


def test_restore_task_accepts_pasted_recovery_text() -> None:
    state = RestoreTaskState(
        recovery_text=_fallback_text_frame(),
        passphrase="secret",
        output_path=Path("recovered"),
    )

    validation = state.validate_task()
    args = state.to_recovery_request()

    assert validation.ready
    assert args.recovery_text_file is None
    assert len(args.frames) == 1


def test_restore_task_rejects_conflicting_signature_source_inputs() -> None:
    state = RestoreTaskState(
        source_paths=[Path("scans")],
        passphrase="secret",
        output_path=Path("recovered"),
        auth_text_file=Path("auth.txt"),
        auth_payloads_file=Path("auth-payloads.json"),
    )

    validation = state.validate_task()

    assert not validation.ready
    assert "RESTORE_SIGNATURE_SOURCE_CONFLICT" in [issue.code for issue in validation.issues]


def test_print_kit_task_is_ready_with_default_output() -> None:
    state = PrintKitTaskState()

    validation = state.validate_task()
    preview = state.preview()

    assert validation.ready
    assert preview.title == "Offline recovery kit to create"
    assert [section.key for section in validation.sections] == [
        "output",
        "layout",
        "variant",
        "qr",
    ]
    assert str(state.execution_plan().output_paths[0]) == "recovery_kit_qr.pdf"


def test_print_kit_task_rejects_invalid_chunk_size() -> None:
    with pytest.raises(ValidationError):
        PrintKitTaskState(chunk_size=0)


def test_add_files_task_reports_missing_required_sections() -> None:
    state = AddFilesTaskState()

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "ADD_FILES_SOURCE_REQUIRED",
        "ADD_FILES_INPUT_REQUIRED",
        "ADD_FILES_UNLOCK_REQUIRED",
    ]


def test_add_files_task_ready_with_documents_files_and_passphrase() -> None:
    state = AddFilesTaskState(
        source_paths=[Path("backup-out")],
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
    )

    validation = state.validate_task()
    preview = state.preview()

    assert validation.ready
    assert preview.title == "Backup update to create"
    args = state.to_add_files_request()
    assert args.scan_paths == ("backup-out",)
    assert args.output_dir == "update-out"
    assert args.allow_stale_head
    assert args.input_paths == ("new-file.txt",)


def test_add_files_task_rejects_removed_folder_identity_field() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AddFilesTaskState(backup_folder=Path("backup-out"))


@pytest.mark.parametrize(
    "source",
    [
        {"source_paths": [Path("renamed.pdf")]},
        {"recovery_text_file": Path("transcribed.txt")},
        {"payloads_file": Path("collected-payloads.txt")},
    ],
)
def test_add_files_requires_freshness_for_every_document_source(source) -> None:
    state = AddFilesTaskState(
        **source,
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
        output_dir=Path("update-out"),
    )

    validation = state.validate_task()

    assert not validation.ready
    assert len(validation.issues) == 1
    assert validation.issues[0].code == "ADD_FILES_HEAD_TRUST_REQUIRED"

    state.allow_stale_head = True
    assert state.validate_task().ready
    state.allow_stale_head = False
    state.expected_head_doc_hash = "ab" * 32
    assert state.validate_task().ready


def test_add_files_automatic_destination_is_deferred_until_verified_review() -> None:
    state = AddFilesTaskState(
        source_paths=[Path("documents")],
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
        allow_stale_head=True,
    )

    assert state.validate_task().ready
    assert state.resolved_output_dir() is None
    assert state.to_add_files_request().output_dir is None
    assert state.execution_plan().output_paths == ()


def test_add_files_task_decodes_pasted_text_and_forwards_signature_source() -> None:
    state = AddFilesTaskState(
        recovery_text=_fallback_text_frame(),
        auth_text_file=Path("signature.txt"),
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
        output_dir=Path("update-out"),
        allow_stale_head=True,
    )

    request = state.to_add_files_request()

    assert state.validate_task().ready
    assert len(request.frames) == 1
    assert request.frames[0].frame_type == FrameType.MAIN_DOCUMENT
    assert request.auth_text_file == "signature.txt"
    assert request.scan_paths == ()
    assert request.recovery_text_file is None


def test_add_files_task_preserves_mixed_document_carriers() -> None:
    state = AddFilesTaskState(
        source_paths=[Path("renamed-root.pdf"), Path("scanned-update.png")],
        recovery_text=_fallback_text_frame(),
        recovery_text_file=Path("transcribed.txt"),
        payloads_file=Path("payloads.txt"),
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
        output_dir=Path("update-out"),
        expected_head_doc_hash="ab" * 32,
    )

    request = state.to_add_files_request()
    source_request = state.source_assessment_request()

    assert state.validate_task().ready
    assert source_request is not None
    assert source_request.source_kind == "recovery_inputs"
    assert request.scan_paths == ("renamed-root.pdf", "scanned-update.png")
    assert len(request.frames) == 1
    assert request.recovery_text_file == "transcribed.txt"
    assert request.payloads_file == "payloads.txt"


def test_add_files_task_exposes_advanced_update_options() -> None:
    state = AddFilesTaskState(
        source_paths=[Path("backup-out")],
        output_dir=Path("update-out"),
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
        base_dir=Path("."),
        expected_head_doc_hash="ab" * 32,
        qr_chunk_size=384,
    )

    validation = state.validate_task()
    preview = state.preview()
    args = state.to_add_files_request()

    assert validation.ready
    assert validation.sections[-1].key == "advanced"
    assert "No new recovery sheets" in validation.sections[-1].summary
    assert [item.label for item in preview.items] == [
        "Backup source",
        "Files",
        "Unlock",
        "Destination",
        "Backup version",
        "Verification source",
        "Recovery sheets",
        "Update mode",
        "New documents",
        "QR density",
    ]
    assert args.base_directory == "."
    assert args.expected_head_doc_hash == "ab" * 32
    assert args.qr_chunk_size == 384


def test_add_files_review_states_update_rules_and_freshness_scope() -> None:
    state = AddFilesTaskState(
        source_paths=[Path("backup-out")],
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new-file.txt")],
        passphrase="secret",
    )

    plan = state.execution_plan()

    assert "Matching paths are replaced" in plan.safety_notes[1]
    assert "not deleted or renamed" in plan.safety_notes[1]
    assert "newest valid version in the documents you loaded" in plan.trust_notes[1]
    assert plan.output_paths == (Path("update-out"),)
    assert plan.read_paths[0] == Path("backup-out")
    recovery_sheet_note = next(
        note for note in plan.recovery_notes if "passphrase and signing key" in note
    )
    assert "uses the same passphrase and signing key" in recovery_sheet_note
    assert "No new recovery sheets" in recovery_sheet_note


def test_add_files_task_rejects_invalid_qr_chunk_size() -> None:
    with pytest.raises(ValidationError):
        AddFilesTaskState(qr_chunk_size=0)


def test_add_files_task_rejects_invalid_recovery_sheet_quorum() -> None:
    with pytest.raises(ValidationError):
        AddFilesTaskState(
            create_recovery_sheets=True,
            recovery_threshold=4,
            recovery_sheet_count=3,
        )


def test_rebuild_task_reports_missing_required_sections() -> None:
    state = RebuildTaskState()

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "REBUILD_SOURCE_REQUIRED",
        "REBUILD_UNLOCK_REQUIRED",
        "REBUILD_OUTPUT_REQUIRED",
    ]


def test_rebuild_folder_import_requires_an_explicit_freshness_basis() -> None:
    state = RebuildTaskState(
        backup_folder=Path("renamed-documents"),
        passphrase="secret",
        output_dir=Path("rebuilt"),
    )

    assert [issue.code for issue in state.validate_task().issues] == ["REBUILD_HEAD_TRUST_REQUIRED"]

    state.expected_head_doc_hash = "ab" * 32
    assert state.validate_task().ready
    state.expected_head_doc_hash = None
    state.allow_stale_head = True
    assert state.validate_task().ready


def test_rebuild_task_ready_with_folder_passphrase_and_output() -> None:
    state = RebuildTaskState(
        backup_folder=Path("backup-out"),
        allow_stale_head=True,
        passphrase="secret",
        output_dir=Path("rebuilt"),
    )

    validation = state.validate_task()
    preview = state.preview()

    assert validation.ready
    assert preview.title == "Rebuilt backup to create"
    credentials = next(item for item in preview.items if item.label == "Credentials")
    assert credentials.detail == "Same passphrase; embedded signing key preserved"
    args = state.to_rebuild_request()
    assert args.backup_folder == Path("backup-out")
    assert args.output_dir == Path("rebuilt")

    plan = state.execution_plan()
    assert "newest valid version in the documents you loaded" in plan.trust_notes[1]
    assert (
        "passphrase stays the same; an embedded signing key is preserved"
        in (plan.recovery_notes[2])
    )
    assert "Use Create backup" in plan.recovery_notes[3]


def test_rebuild_task_exposes_signature_source_inputs() -> None:
    state = RebuildTaskState(
        backup_folder=Path("backup-out"),
        allow_stale_head=True,
        passphrase="secret",
        output_dir=Path("rebuilt"),
        auth_payloads_file=Path("auth-payloads.json"),
    )

    validation = state.validate_task()
    preview = state.preview()
    args = state.to_rebuild_request()

    assert validation.ready
    assert next(item.detail for item in preview.items if item.label == "Verification source") == (
        "Signature payload: auth-payloads.json"
    )
    assert args.auth_text_file is None
    assert args.auth_payloads_file == Path("auth-payloads.json")


def test_rebuild_task_exposes_qr_chunk_size_override() -> None:
    state = RebuildTaskState(
        backup_folder=Path("backup-out"),
        allow_stale_head=True,
        passphrase="secret",
        output_dir=Path("rebuilt"),
        qr_chunk_size=384,
    )

    validation = state.validate_task()
    preview = state.preview()
    args = state.to_rebuild_request()

    assert validation.ready
    assert next(item.detail for item in preview.items if item.label == "QR density") == (
        "384 bytes"
    )
    assert args.qr_chunk_size == 384


def test_rebuild_task_rejects_invalid_qr_chunk_size() -> None:
    with pytest.raises(ValidationError):
        RebuildTaskState(qr_chunk_size=0)


def test_rebuild_task_rejects_conflicting_signature_source_inputs() -> None:
    state = RebuildTaskState(
        backup_folder=Path("backup-out"),
        allow_stale_head=True,
        passphrase="secret",
        output_dir=Path("rebuilt"),
        auth_text_file=Path("auth.txt"),
        auth_payloads_file=Path("auth-payloads.json"),
    )

    validation = state.validate_task()

    assert not validation.ready
    assert "REBUILD_SIGNATURE_SOURCE_CONFLICT" in [issue.code for issue in validation.issues]


def test_replace_recovery_docs_task_reports_missing_required_sections() -> None:
    state = ReplaceRecoveryDocsTaskState()

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == [
        "REPLACE_RECOVERY_SOURCE_REQUIRED",
        "REPLACE_RECOVERY_UNLOCK_REQUIRED",
        "REPLACE_RECOVERY_OUTPUT_REQUIRED",
    ]


def test_replace_recovery_docs_task_ready_with_scan_passphrase_and_output() -> None:
    state = ReplaceRecoveryDocsTaskState(
        source_paths=[Path("scans")],
        passphrase="secret",
        output_dir=Path("replacement-docs"),
        allow_stale_head=True,
    )

    validation = state.validate_task()
    preview = state.preview()

    assert validation.ready
    assert preview.title == "Replacement recovery sheets to create"
    args = state.to_replacement_recovery_request()
    assert args.scan_paths == (Path("scans"),)
    assert args.output_dir == Path("replacement-docs")
    assert args.shard_threshold == 2
    assert args.shard_count == 3
    assert args.create_passphrase_shards
    assert not args.create_signing_key_shards


def test_replace_recovery_docs_signing_key_count_enables_signing_key_replacements() -> None:
    state = ReplaceRecoveryDocsTaskState(
        payloads_file=Path("main_payloads.txt"),
        recovery_payload_files=[Path("recovery_payloads.txt")],
        signing_key_recovery_payload_files=[Path("signing_payloads.txt")],
        output_dir=Path("replacement-docs"),
        create_passphrase_recovery=False,
        signing_key_replacement_count=1,
    )

    args = state.to_replacement_recovery_request()
    preview = state.preview()

    assert not args.create_passphrase_shards
    assert args.create_signing_key_shards
    assert args.signing_key_replacement_count == 1
    assert args.signing_key_shard_payload_files == (Path("signing_payloads.txt"),)
    assert any(item.label == "Existing key payloads" for item in preview.items)


def test_replace_recovery_docs_accepts_pasted_recovery_text() -> None:
    state = ReplaceRecoveryDocsTaskState(
        recovery_text=_fallback_text_frame(),
        passphrase="secret",
        output_dir=Path("replacement-docs"),
    )

    validation = state.validate_task()
    args = state.to_replacement_recovery_request()

    assert validation.ready
    assert args.recovery_text_file is None
    assert len(args.frames) == 1
    assert args.input_label == "Pasted recovery text"


def test_replace_recovery_docs_signing_key_recovery_outputs_preview_and_args() -> None:
    state = ReplaceRecoveryDocsTaskState(
        payloads_file=Path("main_payloads.txt"),
        recovery_payload_files=[Path("recovery_payloads.txt")],
        output_dir=Path("replacement-docs"),
        create_signing_key_recovery=True,
        signing_key_recovery_threshold=3,
        signing_key_recovery_count=5,
    )

    preview = state.preview()
    args = state.to_replacement_recovery_request()

    assert any(item.label == "Signing-key sheets" for item in preview.items)
    assert args.create_signing_key_shards
    assert args.signing_key_shard_threshold == 3
    assert args.signing_key_shard_count == 5


def test_settings_task_reports_unsupported_design() -> None:
    snapshot = get_config_snapshot(DEFAULT_CONFIG_PATH)
    values = copy.deepcopy(snapshot.values)
    values["render"]["style"] = "unknown"
    state = SettingsTaskState(
        values=values,
        options={"render_styles": ("sentinel",)},
    )

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == ["SETTINGS_UNSUPPORTED_VALUE"]


def test_settings_descriptors_cover_config_snapshot() -> None:
    snapshot = get_config_snapshot(DEFAULT_CONFIG_PATH)
    state = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)

    descriptor_paths = {descriptor.path for descriptor in state.descriptors()}

    assert descriptor_paths == _leaf_paths(snapshot.values)


def test_settings_enum_descriptors_reference_config_options() -> None:
    snapshot = get_config_snapshot(DEFAULT_CONFIG_PATH)
    state = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)

    for descriptor in state.descriptors():
        if descriptor.kind != "enum":
            continue
        assert descriptor.option_key is not None
        assert descriptor.option_key in snapshot.options
        options = tuple(str(option) for option in snapshot.options[descriptor.option_key])
        value = state.setting_value(descriptor.key)
        if value is not None:
            assert str(value) in options


def test_settings_task_validates_extension_chunking_profile() -> None:
    state = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    state.set_setting_value("extension_chunk_target", 32 * 1024)
    state.set_setting_value("extension_chunk_min", 64 * 1024)
    state.set_setting_value("extension_chunk_max", 128 * 1024)

    validation = state.validate_task()

    assert not validation.ready
    assert [issue.code for issue in validation.issues] == ["SETTINGS_EXTENSION_CHUNKING_INVALID"]


def test_settings_task_warns_once_for_custom_extension_chunking_profile() -> None:
    state = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    state.set_setting_value("extension_chunk_target", 32 * 1024)
    state.set_setting_value("extension_chunk_min", 8 * 1024)
    state.set_setting_value("extension_chunk_max", 128 * 1024)

    validation = state.validate_task()

    assert validation.ready
    assert [issue.code for issue in validation.issues] == ["SETTINGS_RISKY_CUSTOM_VALUE"]
    assert validation.issues[0].section == "extension_chunk_target"


def test_settings_task_writes_common_defaults(tmp_path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    state = SettingsTaskState.from_current(config_path)
    state.set_setting_value("render_style", "sentinel")
    state.set_setting_value("page_size", "LETTER")
    state.set_setting_value("backup_output_dir", "backup-out")

    result = state.execute()
    snapshot = get_config_snapshot(config_path)

    assert result.message == "Settings saved."
    assert result.output_paths == (config_path,)
    assert snapshot.values["page"]["size"] == "LETTER"
    assert snapshot.values["defaults"]["backup"]["output_dir"] == "backup-out"


def _leaf_paths(value: object, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    if isinstance(value, dict):
        paths: set[tuple[str, ...]] = set()
        for key, child in value.items():
            paths.update(_leaf_paths(child, (*prefix, str(key))))
        return paths
    return {prefix}


def _choices(state: BackupTaskState) -> tuple[dict[str, object], set[str]]:
    return state.model_dump(), set(state.model_fields_set)


@pytest.mark.parametrize(
    "change",
    [
        lambda state: state.set_sheet_count(-1),
        lambda state: state.set_sheet_count(256),
        lambda state: state.set_needed(0),
        lambda state: state.set_needed(6),
        lambda state: state.set_passphrase_words(13),
        lambda state: state.set_own_passphrase(""),
    ],
)
def test_a_refused_choice_leaves_the_backup_as_it_was(change) -> None:
    state = BackupTaskState()
    state.set_sheet_count(5)
    state.set_own_passphrase("private words")
    before = _choices(state)

    issue = change(state)

    assert issue is not None
    assert issue.severity == "error"
    assert "private words" not in repr(issue)
    assert _choices(state) == before


CHOICES = st.one_of(
    st.tuples(st.just("set_sheet_count"), st.integers(-1, 6) | st.sampled_from([255, 256])),
    st.tuples(st.just("set_needed"), st.integers(-1, 7)),
    st.tuples(st.just("set_passphrase_words"), st.sampled_from([0, 12, 13, 24])),
    st.tuples(
        st.just("set_own_passphrase"), st.sampled_from([None, "", "private", "private\nwords"])
    ),
    st.tuples(st.just("set_signing_key"), st.sampled_from(["embedded", "sharded"])),
)
STEPS = st.tuples(
    st.sampled_from(
        ["sheets", "needed", "passphrase", "signing_key", "signing_sheets", "signing_needed"]
    ),
    st.sampled_from([-2, -1, 1, 2]),
)


@given(st.lists(CHOICES | STEPS, max_size=12))
@example([("set_own_passphrase", "private"), ("passphrase", 1)])
@example([("set_own_passphrase", "private\nwords"), ("sheets", -1), ("set_sheet_count", 0)])
@settings(deadline=None)
def test_no_order_of_choices_gives_a_backup_that_can_not_be_made(choices) -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")])

    for name, value in choices:
        before = _choices(state)
        if name.startswith("set_"):
            issue = getattr(state, name)(value)
        else:
            issue = state.step_choice(name, value)

        assert issue is None or _choices(state) == before
        assert "private" not in repr(issue)
        assert "private" not in repr((state.choice_rows("key"), state.held_words()))
        assert state.recoverable_errors() == ()
        assert BackupTaskState.model_validate(state.model_dump()).model_dump() == state.model_dump()


def test_choices_that_need_sheets_are_refused_without_them() -> None:
    state = BackupTaskState()
    state.set_sheet_count(0)
    before = _choices(state)

    assert state.set_needed(1) is not None
    assert state.set_signing_key("sharded") is not None
    assert _choices(state) == before


@pytest.mark.parametrize(
    ("count", "method", "needed"),
    [(3, "recommended_shards", 2), (1, "custom_shards", 1), (12, "custom_shards", 2)],
)
def test_choosing_a_number_of_sheets_sets_everything_that_goes_with_it(
    count: int, method: str, needed: int
) -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")])
    state.set_sheet_count(7)
    assert state.set_sheet_count(count) is None

    recovery = state.facts().recovery
    assert recovery is not None
    assert (state.recovery_method, recovery.total, recovery.required) == (method, count, needed)
    assert (state.to_backup_request().shard_count, state.recoverable_errors()) == (count, ())


def _quorum(state: BackupTaskState) -> tuple[int, int]:
    recovery = state.facts().recovery
    return (recovery.required, recovery.total) if recovery else (0, 0)


def _step(state: BackupTaskState, key: str, *steps: int) -> None:
    for step in steps:
        assert state.step_choice(key, step) is None


@pytest.mark.parametrize("down", [1, 2, 3])
def test_fewer_sheets_and_then_more_again_need_as_many_as_before(down: int) -> None:
    state = BackupTaskState()

    _step(state, "sheets", *[-1] * down, *[1] * down)

    assert _quorum(state) == (2, 3)


def test_more_sheets_bring_back_the_number_needed_that_was_chosen() -> None:
    state = BackupTaskState()
    state.set_sheet_count(5)
    state.set_needed(4)

    state.set_sheet_count(0)
    state.set_sheet_count(2)
    assert _quorum(state) == (2, 2)
    state.set_sheet_count(8)

    assert _quorum(state) == (4, 8)


def test_a_copy_of_a_backup_remembers_how_many_were_needed() -> None:
    state = BackupTaskState()
    state.set_sheet_count(1)

    copy = state.model_copy(deep=True)
    copy.set_sheet_count(3)

    assert _quorum(copy) == (2, 3)


def test_a_new_choice_of_how_many_are_needed_replaces_the_one_before() -> None:
    state = BackupTaskState()
    _step(state, "sheets", -1, -1, 1)
    state.set_needed(1)

    _step(state, "sheets", 1)

    assert _quorum(state) == (1, 3)


def test_a_refused_number_needed_forgets_nothing() -> None:
    state = BackupTaskState()
    state.set_sheet_count(1)
    assert state.set_needed(2) is not None

    state.set_sheet_count(3)

    assert _quorum(state) == (2, 3)


def test_fewer_signing_key_sheets_and_then_more_need_as_many_as_before() -> None:
    state = BackupTaskState()
    state.set_signing_key("sharded")

    _step(state, "signing_sheets", -1, -1, 1, 1)
    signing = state.facts().signing_recovery
    assert signing is not None
    assert (signing.required, signing.total) == (2, 3)

    _step(state, "signing_needed", -1)
    _step(state, "signing_sheets", 1)
    signing = state.facts().signing_recovery
    assert signing is not None
    assert (signing.required, signing.total) == (1, 4)


def test_no_sheets_puts_the_signing_key_back_in_the_backup() -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")])
    state.set_signing_key("sharded")
    state.signing_key_shard_threshold = 1
    state.signing_key_shard_count = 2

    assert state.set_sheet_count(0) is None

    assert state.facts().recovery is None
    assert state.signing_key_mode == "embedded"
    assert state.recoverable_errors() == ()


def test_the_signing_key_gets_its_own_sheets_back_with_the_recovery_sheets() -> None:
    state = BackupTaskState(
        signing_key_mode="sharded", signing_key_shard_threshold=2, signing_key_shard_count=5
    )

    _step(state, "sheets", -3)
    assert state.facts().signing_recovery is None
    copy = state.model_copy(deep=True)
    _step(copy, "sheets", 3)

    assert copy.facts().signing_recovery == SheetQuorum(2, 5)
    assert [issue.section for issue in copy.recoverable_errors()] == ["files"]


def test_a_signing_key_in_the_backup_stays_there_when_sheets_come_back() -> None:
    state = BackupTaskState()
    state.set_signing_key("sharded")
    state.set_signing_key("embedded")

    _step(state, "sheets", -3, 3)

    assert state.facts().signing_recovery is None

    state.set_signing_key("sharded")
    state.set_sheet_count(0)
    assert state.set_signing_key("embedded") is None
    state.set_sheet_count(3)

    assert state.facts().signing_recovery is None


def test_the_signing_key_keeps_the_numbers_of_its_own_sheets() -> None:
    state = BackupTaskState(
        signing_key_mode="sharded", signing_key_shard_threshold=2, signing_key_shard_count=5
    )

    _step(state, "signing_key", -1, 1)
    assert state.facts().signing_recovery == SheetQuorum(2, 5)

    assert state.set_signing_key("sharded") is None
    assert state.facts().signing_recovery == SheetQuorum(2, 5)


@pytest.mark.parametrize("count", [3, 0])
def test_a_passphrase_that_can_not_be_written_down_is_refused(count: int) -> None:
    state = BackupTaskState()
    state.set_sheet_count(count)
    before = _choices(state)

    issue = state.set_own_passphrase("private\udcff")

    assert issue is not None
    assert "private" not in repr(issue)
    assert _choices(state) == before


def test_a_path_that_no_disk_can_have_can_be_unmarked() -> None:
    state = BackupTaskState()
    folder = Path("/bad\0name")
    state.mark(folder)

    assert state.unmark(folder / "inside") is not None
    assert state.unmark(folder) is None

    assert state.marked == ()


def test_a_passphrase_that_can_not_be_printed_keeps_its_sheets() -> None:
    state = BackupTaskState()
    assert state.set_own_passphrase("two\nlines") is None
    before = _choices(state)

    issue = state.set_sheet_count(0)

    assert issue is not None
    assert "two" not in issue.message
    assert "print" in issue.message
    assert _choices(state) == before


def test_without_sheets_a_passphrase_that_can_not_be_printed_is_refused() -> None:
    state = BackupTaskState()
    state.set_sheet_count(0)
    before = _choices(state)

    issue = state.set_own_passphrase("two\nlines")

    assert issue is not None
    assert "lines" not in repr(issue)
    assert _choices(state) == before


def test_a_backup_never_prints_its_passphrase() -> None:
    state = BackupTaskState(passphrase="private words")

    assert "private" not in repr(state)
    assert "private" not in str(state)
    assert state.passphrase == "private words"


def test_your_own_passphrase_and_a_made_up_one_replace_each_other() -> None:
    state = BackupTaskState()
    assert state.set_passphrase_words(12) is None
    assert state.set_own_passphrase("private words") is None
    assert (state.passphrase, state.passphrase_words) == ("private words", None)

    assert state.set_passphrase_words(15) is None
    assert (state.passphrase, state.passphrase_words) == (None, 15)

    state.set_own_passphrase("private words")
    assert state.set_own_passphrase(None) is None
    assert (state.passphrase, state.passphrase_words) == (None, None)


def test_a_chosen_number_of_sheets_survives_changed_settings() -> None:
    settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
    settings.set_setting_value("backup_shard_count", 9)
    settings.set_setting_value("backup_shard_threshold", 8)
    state = BackupTaskState()
    state.set_sheet_count(5)

    recovery = with_saved_defaults(state, settings).facts().recovery

    assert recovery is not None
    assert (recovery.required, recovery.total) == (2, 5)


def test_a_backup_is_saved_in_a_new_folder_with_a_full_path(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    state = BackupTaskState()
    assert state.destination() == BackupDestination(Path.cwd(), "backup-<id>")

    state.output_dir = Path("papers")

    assert state.destination().parent == Path.cwd() / "papers"


def test_paths_can_be_kept_from_a_folder_of_your_own(tmp_path) -> None:
    state = BackupTaskState()

    state.set_base_dir(tmp_path)
    assert state.to_backup_request().base_dir == tmp_path
    state.set_base_dir(None)

    assert state.to_backup_request().base_dir is None


@pytest.fixture
def legal(tmp_path) -> Path:
    folder = tmp_path / "legal"
    folder.mkdir()
    for name in ("deed.pdf", "will.pdf"):
        (folder / name).write_text(name)
    (tmp_path / "codes.txt").write_text("codes")
    return folder


def _stored(state: BackupTaskState) -> tuple[list[str], tuple[str, ...]]:
    prepared = prepare_backup(state.to_backup_request())
    return [item.relative_path for item in prepared.input_files], prepared.input_roots


def test_a_marked_folder_keeps_its_name(legal) -> None:
    state = BackupTaskState()
    state.mark(legal)

    assert (state.input_paths, state.input_dirs) == ([], [legal])
    assert _stored(state) == (["deed.pdf", "will.pdf"], ("legal",))


def test_files_marked_one_by_one_lose_the_name_of_their_folder(legal) -> None:
    state = BackupTaskState()
    state.mark(legal / "deed.pdf")
    state.mark(legal / "will.pdf")

    assert _stored(state) == (["deed.pdf", "will.pdf"], ())


def test_a_folder_and_a_file_beside_it_are_stored_with_the_folder(legal) -> None:
    state = BackupTaskState()
    state.mark(legal)
    state.mark(legal.parent / "codes.txt")

    assert _stored(state)[0] == ["codes.txt", "legal/deed.pdf", "legal/will.pdf"]


@pytest.mark.parametrize("order", [("", "deed.pdf"), ("deed.pdf", "")])
def test_a_file_inside_a_marked_folder_is_never_taken_twice(legal, order) -> None:
    state = BackupTaskState()
    for name in order:
        state.mark(legal / name)

    assert (state.input_paths, state.input_dirs) == ([], [legal])
    assert state.mark_state(legal / "deed.pdf") == "yes"
    assert _stored(state)[0] == ["deed.pdf", "will.pdf"]


def test_a_hidden_file_goes_in_with_its_folder(legal) -> None:
    (legal / ".notes").write_text("hidden")
    state = BackupTaskState()
    state.mark(legal)

    assert _stored(state)[0] == [".notes", "deed.pdf", "will.pdf"]


def test_unmarking_one_file_keeps_the_rest_of_its_folder(legal) -> None:
    (legal / "old").mkdir()
    (legal / "old" / "draft.pdf").write_text("draft")
    state = BackupTaskState()
    state.mark(legal)

    assert state.unmark(legal / "deed.pdf") is None

    assert (state.input_paths, state.input_dirs) == ([legal / "will.pdf"], [legal / "old"])
    assert state.mark_state(legal / "deed.pdf") == "no"
    assert state.mark_state(legal) == "part"
    lookup = state.mark_lookup()
    assert [lookup.state(path) for path in (legal, legal / "deed.pdf")] == ["part", "no"]
    assert _stored(state)[0] == ["old/draft.pdf", "will.pdf"]


def test_unmarking_a_folder_takes_off_all_marks_in_it(legal) -> None:
    state = BackupTaskState()
    state.mark(legal / "deed.pdf")
    state.mark(legal.parent / "codes.txt")

    assert state.unmark(legal) is None

    assert (state.input_paths, state.input_dirs) == ([legal.parent / "codes.txt"], [])


def test_unmarking_in_a_folder_that_is_gone_changes_nothing(tmp_path) -> None:
    gone = tmp_path / "gone"
    state = BackupTaskState(input_dirs=[gone])

    issue = state.unmark(gone / "deed.pdf")

    assert issue is not None
    assert state.input_dirs == [gone]
    assert state.unmark(gone) is None
    assert state.input_dirs == []
