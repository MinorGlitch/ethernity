"""What the user typed stays out of the text that Python makes of an object, as in a log."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import (
    ContentRecoveryTaskState,
    RecoveryTaskState,
    SourceSelection,
)
from ethernity.workflows.shared.requests import RecoveryRequest

SECRET = "zulu-marmalade-4471"


@pytest.mark.parametrize(
    "task",
    [
        RecoveryTaskState,
        ContentRecoveryTaskState,
        AddFilesTaskState,
        RebuildTaskState,
        ReplaceRecoveryDocsTaskState,
        RestoreTaskState,
    ],
)
def test_a_task_does_not_show_a_typed_passphrase(task: type[RecoveryTaskState]) -> None:
    state = task(passphrase=SECRET, config_path=Path("settings.toml"))

    assert SECRET not in repr(state)
    assert SECRET not in str(state)
    assert "settings.toml" in repr(state)


@pytest.mark.parametrize(
    "task",
    [
        ContentRecoveryTaskState,
        AddFilesTaskState,
        ReplaceRecoveryDocsTaskState,
        RestoreTaskState,
    ],
)
def test_a_task_does_not_show_pasted_recovery_text(task: type[ContentRecoveryTaskState]) -> None:
    state = task(recovery_text=SECRET)

    assert SECRET not in repr(state)
    assert SECRET not in str(state)


def test_a_chosen_source_does_not_show_pasted_recovery_text() -> None:
    selection = SourceSelection(
        source_kind="recovery_text",
        source_label="Pasted text",
        source_summary="1 line",
        issue_section="source",
        recovery_text=SECRET,
    )

    assert SECRET not in repr(selection)
    assert SECRET not in repr(selection.snapshot())


def test_a_check_of_new_pages_does_not_show_the_passphrase() -> None:
    request = GeneratedRecoveryCheckRequest(
        documents=(Path("backup.pdf"),),
        passphrase=SECRET,
        base_request=RecoveryRequest(passphrase=SECRET),
    )

    assert SECRET not in repr(request)
