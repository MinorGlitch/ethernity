from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.presentation.recovery import (
    pasted_text_summary,
    recovery_text_summary,
    signature_source_summary,
    unlock_input_summary,
)
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.tasks.recovery_inputs import (
    ParsedRecoveryText,
    has_recovery_source,
    has_unlock_inputs,
)
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import SourceSelection
from ethernity.workflows.shared.requests import RecoveryRequest

SECRET = "zulu-marmalade-4471"
# The fields of each task that hold what was typed or read to open a backup.
SECRET_FIELDS: list[tuple[type[BaseModel], set[str]]] = [
    (BackupTaskState, {"passphrase"}),
    (RestoreTaskState, {"passphrase", "recovery_text"}),
    (AddFilesTaskState, {"passphrase", "recovery_text"}),
    (RebuildTaskState, {"passphrase"}),
    (ReplaceRecoveryDocsTaskState, {"passphrase", "recovery_text"}),
    (PrintKitTaskState, set()),
]
PRINTS_WHAT_IT_REFUSES = pytest.mark.xfail(
    strict=True,
    reason="ethernity run add-files prints this error as it is, and its output must not change",
)


@dataclass
class _UnlockInputs:
    passphrase: str | None = None
    recovery_documents: list[Path] = field(default_factory=list)
    recovery_payload_files: list[Path] = field(default_factory=list)


@dataclass
class _RecoveryInputs:
    source_paths: list[Path] = field(default_factory=list)
    recovery_text: str | None = None
    recovery_text_file: Path | None = None
    payloads_file: Path | None = None


def test_unlock_input_summary_preserves_precedence_and_counts() -> None:
    inputs = _UnlockInputs(
        passphrase="secret",
        recovery_documents=[Path("one.pdf"), Path("two.pdf")],
        recovery_payload_files=[Path("payload.txt")],
    )

    assert has_unlock_inputs(inputs)
    assert unlock_input_summary(inputs) == "Passphrase"

    inputs.passphrase = None
    assert unlock_input_summary(inputs) == "2 shards"

    inputs.recovery_documents.clear()
    assert unlock_input_summary(inputs) == "1 recovery data file"

    inputs.recovery_payload_files.clear()
    assert not has_unlock_inputs(inputs)
    assert unlock_input_summary(inputs) == "Choose an unlock method"


def test_recovery_source_inputs_accepts_each_supported_source() -> None:
    assert not has_recovery_source(_RecoveryInputs())
    assert has_recovery_source(_RecoveryInputs(source_paths=[Path("scan.png")]))
    assert has_recovery_source(_RecoveryInputs(recovery_text="frame"))
    assert has_recovery_source(_RecoveryInputs(recovery_text_file=Path("fallback.txt")))
    assert has_recovery_source(_RecoveryInputs(payloads_file=Path("payloads.txt")))


def test_recovery_presentation_preserves_user_facing_text() -> None:
    assert signature_source_summary(Path("signature.txt"), None) == "Signature text: signature.txt"
    assert signature_source_summary(None, Path("payloads.txt")) == (
        "Signature payload: payloads.txt"
    )
    assert pasted_text_summary("one\n\n two\n") == "Pasted text: 2 lines"
    assert recovery_text_summary(None) == "Pasted recovery text"
    assert recovery_text_summary("one") == "Pasted recovery text: 1 line"
    assert recovery_text_summary("one\n\ntwo") == "Pasted recovery text: 2 lines"


def test_recovery_text_parsers_share_empty_and_invalid_input_handling() -> None:
    assert ParsedRecoveryText.parse(None).require_frames() == ()
    assert ParsedRecoveryText.parse(None).error is None
    assert ParsedRecoveryText.parse("not recovery text").error is not None


@pytest.mark.parametrize(("task", "secret_fields"), SECRET_FIELDS)
def test_a_task_never_shows_what_was_typed_to_open_a_backup(
    task: type[BaseModel], secret_fields: set[str]
) -> None:
    texts = {
        name for name, field in task.model_fields.items() if field.annotation == (str | None)
    } - {"design", "expected_head_doc_hash", "extension_doc_hash"}
    assert texts == secret_fields, "A new text field: is it a secret?"

    state = task(**dict.fromkeys(secret_fields, SECRET), config_path=Path("settings.toml"))

    assert all(getattr(state, name) == SECRET for name in secret_fields)
    for shown in (repr(state), str(state), repr([state.model_copy()])):
        assert "settings.toml" in shown
        assert SECRET not in shown
        assert not any(f"{name}=" in shown for name in secret_fields)


def test_read_recovery_text_is_not_shown() -> None:
    parsed = ParsedRecoveryText.parse(SECRET)

    assert parsed.text == SECRET
    assert SECRET not in repr(parsed)


def test_a_chosen_source_does_not_show_pasted_recovery_text() -> None:
    selection = SourceSelection(
        source_kind="recovery_text",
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


@pytest.mark.parametrize(
    ("task", "secret_fields"),
    [
        pytest.param(
            task, fields, marks=PRINTS_WHAT_IT_REFUSES if task is AddFilesTaskState else ()
        )
        for task, fields in SECRET_FIELDS
    ],
)
def test_an_error_about_a_task_never_repeats_a_value(
    task: type[BaseModel], secret_fields: set[str]
) -> None:
    secrets = dict.fromkeys(secret_fields, SECRET)
    state = task(**secrets)

    attempts: list[Callable[[], object]] = [
        # What was typed ends up in the wrong field, or in a wrong form.
        lambda: setattr(state, "config_path", [SECRET]),
        lambda: task.model_validate(SECRET),
        *(partial(setattr, state, name, [SECRET]) for name in secret_fields),
        # Something else is wrong while the task holds a secret.
        lambda: task(**secrets, config_path=1),
    ]
    if "design" in task.model_fields:
        attempts.append(lambda: task(**secrets, paper_size="A4", design="unknown"))
    for attempt in attempts:
        with pytest.raises(ValidationError) as refused:
            attempt()
        assert SECRET not in str(refused.value)
        assert SECRET not in repr(refused.value)
    with pytest.raises(ValidationError, match="extra_forbidden") as refused:
        task(unknown=SECRET)
    assert SECRET not in str(refused.value)
    assert SECRET not in repr(refused.value)
