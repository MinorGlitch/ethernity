from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Literal, Protocol

from ethernity.tasks.file_scan import absolute_path
from ethernity.tasks.file_summary import display_path
from ethernity.tasks.models import TaskIssue, TaskIssueSeverity, TaskSectionStatus
from ethernity.workflows.shared.outputs import backup_output_path

ExistingOutputTarget = Literal["output_folder", "pdf_file"]
BACKUP_OUTPUT_NOTE = (
    "A new backup-<id> folder will be created inside the destination. "
    "Existing backups stay unchanged."
)


def planned_backup_output(parent: Path | None) -> Path:
    return backup_output_path(parent, "<id>")


def backup_destination_issues(parent: Path | None) -> tuple[TaskIssue, ...]:
    directory = planned_backup_output(parent).parent
    for ancestor in (directory, *directory.parents):
        if ancestor.exists() and not ancestor.is_dir():
            return (
                TaskIssue(
                    code="BACKUP_DESTINATION_NOT_DIRECTORY",
                    message=f"Choose a folder; this path is a file: {display_path(ancestor)}",
                    section="output",
                ),
            )
    return ()


def check_save_folder(path: Path, *, must_be_new: bool = False) -> TaskIssue | None:
    """Look at the disk to tell what is wrong with a folder to save in, in a few words.

    ``must_be_new`` is for a folder that the task makes itself and never writes over.
    Whether the folder can be written to is only a hint, so saving can still fail. This reads the
    disk, which can be slow: call it from a worker.
    """

    if os.path.expanduser(path).startswith("~"):
        return _save_folder_issue("NO_HOME", "there is no user with this name")
    path = absolute_path(path)
    if not _is_possible(path):
        return _save_folder_issue("BAD_NAME", "a folder can't have this name")
    there = os.path.lexists(path)
    if there and must_be_new:
        return _save_folder_issue("EXISTS", "it won't be replaced")
    # None on a drive that is not there.
    nearest = next((folder for folder in (path, *path.parents) if os.path.lexists(folder)), None)
    if nearest is not None and not os.path.exists(nearest):
        return _save_folder_issue("DEAD_LINK", "this link leads to a folder that is not there")
    if nearest is not None and not nearest.is_dir():
        return _save_folder_issue("IS_A_FILE", "this is a file, not a folder")
    if nearest is None or not os.access(nearest, os.W_OK | os.X_OK):
        words = "this folder is read-only" if there else "this folder can't be made here"
        return _save_folder_issue("READ_ONLY", words)
    if there or must_be_new:
        return None
    return _save_folder_issue("NEW", "this folder will be made", severity="info")


def _is_possible(path: Path) -> bool:
    """Tell whether the disk can have a path like this, whether it is there or not."""

    try:
        os.lstat(path)
    except ValueError:
        return False
    except OSError as error:
        return error.errno != errno.ENAMETOOLONG
    return True


def _save_folder_issue(
    reason: str, message: str, *, severity: TaskIssueSeverity = "error"
) -> TaskIssue:
    return TaskIssue(
        code=f"SAVE_FOLDER_{reason}", message=message, severity=severity, section="output"
    )


def selected_output_status(path: Path | None) -> TaskSectionStatus:
    if path is None:
        return "missing"
    if path.exists():
        return "warning"
    return "ready"


def existing_output_summary(
    path: Path | None,
    *,
    target: ExistingOutputTarget,
    missing_summary: str,
) -> str:
    if path is None:
        return missing_summary
    if not path.exists():
        return display_path(path)
    if target == "pdf_file":
        return f"Existing PDF: {display_path(path)}"
    return f"Existing output folder: {display_path(path)}"


def existing_output_warning(
    path: Path | None,
    *,
    code: str,
    target: ExistingOutputTarget,
) -> tuple[TaskIssue, ...]:
    if path is None or not path.exists():
        return ()
    return (
        TaskIssue(
            code=code,
            message=_existing_output_message(target),
            severity="warning",
            section="output",
        ),
    )


def _existing_output_message(target: ExistingOutputTarget) -> str:
    if target == "pdf_file":
        return "Selected PDF file already exists and may be replaced."
    return (
        "Selected output folder already exists; generated files with the same names may be "
        "replaced."
    )


class GeneratedBackupOutputs(Protocol):
    @property
    def qr_path(self) -> Path: ...
    @property
    def recovery_path(self) -> Path: ...
    @property
    def shard_paths(self) -> tuple[Path, ...]: ...
    @property
    def signing_key_shard_paths(self) -> tuple[Path, ...]: ...
    @property
    def kit_index_path(self) -> Path | None: ...


def generated_output_paths(result: GeneratedBackupOutputs) -> tuple[Path, ...]:
    documents = (
        result.qr_path,
        result.recovery_path,
        *result.shard_paths,
        *result.signing_key_shard_paths,
    )
    return documents if result.kit_index_path is None else (*documents, Path(result.kit_index_path))


def generated_recovery_check_paths(result: GeneratedBackupOutputs) -> tuple[Path, ...]:
    return (result.qr_path, *result.shard_paths, *result.signing_key_shard_paths)
