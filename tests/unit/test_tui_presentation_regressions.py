from __future__ import annotations

from pathlib import Path
from typing import cast

from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.models import (
    TaskExecutionPlan,
    TaskIssue,
    TaskPreview,
    TaskSection,
    TaskValidation,
)
from ethernity.tasks.presentation.builder import build_task_presentation
from ethernity.tasks.presentation.registry import build_review_details
from ethernity.tasks.presentation.workflow_add_files import add_files_auxiliary_groups
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.task_types import TaskKey, TaskState


def _section(key: str) -> TaskSection:
    return TaskSection(key=key, title=key.title(), status="ready", summary="Complete")


def test_blocking_issue_can_never_present_ready_readiness() -> None:
    validation = TaskValidation(
        sections=tuple(
            _section(key) for key in ("files", "recovery", "print", "output", "advanced")
        ),
        issues=(
            TaskIssue(
                code="BLOCKED_RECOVERY",
                message="Choose a usable recovery method.",
                section="recovery",
            ),
        ),
    )

    presentation = build_task_presentation(
        task_key="backup",
        title="Create backup",
        state=BackupTaskState(),
        validation=validation,
        preview=TaskPreview(title="Backup"),
        primary_label="Review backup",
        diagnostics_available=False,
    )

    assert not presentation.validation_ready
    assert presentation.ready_count == presentation.total_count - 1
    assert presentation.readiness_label != "Ready to review"


def test_add_files_control_values_are_typed_not_inferred_from_copy() -> None:
    state = AddFilesTaskState(
        auth_text_file=Path("signature.txt"),
    )
    sections = {section.key: section for section in state.sections()}

    advanced = add_files_auxiliary_groups(state, sections["advanced"])[0]
    controls = {item.key: item.control_value for item in advanced.values}

    assert controls == {
        "update-mode": "cumulative",
        "update-mode-locked": "editable",
        "base-dir": "automatic",
        "qr-chunk-size": "default",
        "signature-source": "text",
        "recovery-sheets": "off",
    }


def test_empty_rebuild_controls_do_not_claim_a_backup_is_loaded() -> None:
    state = RebuildTaskState()
    presentation = build_task_presentation(
        task_key="rebuild",
        title="Rebuild a backup",
        state=state,
        validation=state.validate_task(),
        preview=state.preview(),
        primary_label="Review rebuild",
        diagnostics_available=False,
    )

    [advanced] = presentation.workspace_groups
    assert advanced.key == "advanced"
    controls = {item.key: item.control_value for item in advanced.values}
    assert controls["source-status"] == "empty"


def test_review_details_describe_each_task() -> None:
    cases = (
        (
            "backup",
            BackupTaskState(
                input_paths=[Path("records.txt")],
                recovery_method="custom_shards",
                shard_threshold=3,
                shard_count=5,
                output_dir=Path("backup-out"),
            ),
            TaskExecutionPlan(summary="Backup", output_paths=(Path("backup-out"),)),
            {
                "Files": "1 file",
                "Recovery": "5 sheets, 3 needed to restore",
                "Destination": str(Path("backup-out").absolute()),
            },
        ),
        (
            "restore",
            RestoreTaskState(
                payloads_file=Path("recovery.bin"),
                passphrase="secret",
                target="original",
                allow_unsigned=True,
                output_path=Path("restored"),
            ),
            TaskExecutionPlan(summary="Restore", output_paths=(Path("restored"),)),
            {
                "Source": "Exported backup data",
                "Unlock": "Passphrase",
                "Version": "Initial backup only",
                "Signature": "Unsigned legacy backups allowed",
            },
        ),
        (
            "add_files",
            AddFilesTaskState(
                source_paths=[Path("backup")],
                output_dir=Path("update-out"),
                allow_stale_head=True,
                input_paths=[Path("changed.txt")],
                passphrase="secret",
            ),
            TaskExecutionPlan(summary="Update", output_paths=(Path("backup"),)),
            {
                "Changes": "1 file, replacing matching paths",
                "Source version": "Newest loaded version accepted",
                "Recovery sheets": "No new recovery sheets",
            },
        ),
        (
            "rebuild",
            RebuildTaskState(
                source_paths=[Path("scan.pdf")],
                passphrase="secret",
                allow_stale_head=True,
                output_dir=Path("rebuilt"),
            ),
            TaskExecutionPlan(summary="Rebuild", output_paths=(Path("rebuilt"),)),
            {
                "Source": "1 document input",
                "Source version": "Latest loaded version accepted",
                "Layout": "A4, Sentinel",
            },
        ),
        (
            "replace_recovery_docs",
            ReplaceRecoveryDocsTaskState(
                payloads_file=Path("recovery.bin"),
                passphrase="secret",
                recovery_threshold=3,
                recovery_document_count=5,
                signing_key_recovery_threshold=2,
                signing_key_recovery_count=4,
                output_dir=Path("replacement"),
            ),
            TaskExecutionPlan(summary="Replace", output_paths=(Path("replacement"),)),
            {
                "Recovery sheets": "5 sheets; any 3 can restore",
                "Signing-key sheets": "4 new sheets (2 required)",
            },
        ),
        (
            "kit",
            PrintKitTaskState(
                variant="scanner",
                paper_size="LETTER",
                design="forge",
                chunk_size=384,
                output_path=Path("kit.pdf"),
            ),
            TaskExecutionPlan(summary="Kit", output_paths=(Path("kit.pdf"),)),
            {
                "Kit type": "Paste text + scan QR codes",
                "Layout": "Letter, Forge",
                "QR sizing": "384-byte chunks",
            },
        ),
    )

    for task, state, plan, expected in cases:
        details = {
            detail.label: detail.value
            for detail in build_review_details(
                cast(TaskKey, task),
                cast(TaskState, state),
                plan,
            )
        }
        assert details.items() >= expected.items()
