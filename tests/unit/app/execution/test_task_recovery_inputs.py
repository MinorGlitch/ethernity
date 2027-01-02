from __future__ import annotations

import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.kit.service import KitRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery.inputs import (
    ParsedRecoveryText,
    RecoveryInputs,
)
from ethernity.run.commands.recovery_inputs import (
    signature_source_summary,
    source_summary,
    unlock_input_summary,
)

SECRET = "zulu-marmalade-4471"
# The fields of each task that hold what was typed or read to open a backup.
SECRET_FIELDS: list[tuple[type[BaseModel], set[str]]] = [
    (BackupRequest, {"passphrase"}),
    (RestoreRequest, {"passphrase", "recovery_text"}),
    (AddFilesRequest, {"passphrase", "recovery_text"}),
    (RebuildRequest, {"passphrase", "recovery_text"}),
    (ReplacementRecoveryRequest, {"passphrase", "recovery_text"}),
    (KitRequest, set()),
]


def test_unlock_input_summary_preserves_precedence_and_counts() -> None:
    request = RestoreRequest(
        inputs=RecoveryInputs(
            passphrase="secret",
            recovery_documents=[Path("one.pdf"), Path("two.pdf")],
            recovery_payload_files=[Path("payload.txt")],
        ),
    )

    assert request.has_unlock_inputs
    assert unlock_input_summary(request.inputs) == "Passphrase"

    request.inputs.passphrase = None
    assert unlock_input_summary(request.inputs) == "2 shards"

    request.inputs.recovery_documents.clear()
    assert unlock_input_summary(request.inputs) == "1 recovery data file"

    request.inputs.recovery_payload_files.clear()
    assert not request.has_unlock_inputs
    assert unlock_input_summary(request.inputs) == "Choose an unlock method"


def test_recovery_source_inputs_accepts_each_supported_source() -> None:
    assert not RecoveryInputs().has_source
    assert RecoveryInputs(source_paths=[Path("scan.png")]).has_source
    assert RecoveryInputs(recovery_text="frame").has_source
    assert RecoveryInputs(recovery_text_file=Path("fallback.txt")).has_source
    assert RecoveryInputs(payloads_file=Path("payloads.txt")).has_source


def test_recovery_presentation_preserves_user_facing_text() -> None:
    assert signature_source_summary(Path("signature.txt"), None) == "Signature text: signature.txt"
    assert signature_source_summary(None, Path("payloads.txt")) == (
        "Signature payload: payloads.txt"
    )
    selection = RestoreRequest(
        inputs=RecoveryInputs(
            source_paths=[Path("backup.pdf"), Path("update.pdf")],
            recovery_text_file=Path("printed.txt"),
            payloads_file=Path("payloads.txt"),
        ),
    ).source_selection()
    assert selection is not None
    assert source_summary(selection) == "2 items: backup.pdf and 1 more; printed.txt; payloads.txt"


def test_recovery_text_parsers_share_empty_and_invalid_input_handling() -> None:
    assert ParsedRecoveryText.parse(None).require_frames() == ()
    assert ParsedRecoveryText.parse(None).error is None
    assert ParsedRecoveryText.parse("not recovery text").error is not None


@pytest.mark.parametrize(("task", "secret_fields"), SECRET_FIELDS)
def test_a_task_never_shows_what_was_typed_to_open_a_backup(
    task: type[BaseModel], secret_fields: set[str]
) -> None:
    fields = task.model_fields.copy()
    if "inputs" in fields:
        fields.update(RecoveryInputs.model_fields)
    texts = {name for name, field in fields.items() if field.annotation == (str | None)} - {
        "design",
        "expected_head_doc_hash",
        "extension_doc_hash",
    }
    assert texts == secret_fields, "A new text field: is it a secret?"

    secrets = dict.fromkeys(secret_fields, SECRET)
    options = {"inputs": RecoveryInputs(**secrets)} if "inputs" in task.model_fields else secrets
    state = task(**options, config_path=Path("settings.toml"))

    credentials = getattr(state, "inputs", state)
    assert all(getattr(credentials, name) == SECRET for name in secret_fields)
    for shown in (repr(state), str(state), repr([state.model_copy()])):
        assert "settings.toml" in shown
        assert SECRET not in shown
        assert not any(re.search(rf"\b{name}=", shown) for name in secret_fields)


def test_read_recovery_text_is_not_shown() -> None:
    parsed = ParsedRecoveryText.parse(SECRET)

    assert parsed.text == SECRET
    assert SECRET not in repr(parsed)


def test_a_chosen_source_does_not_show_pasted_recovery_text() -> None:
    selection = RestoreRequest(inputs=RecoveryInputs(recovery_text=SECRET)).source_selection()
    assert selection is not None
    assert SECRET not in repr(selection)
    assert SECRET not in repr(selection.snapshot())


def test_a_check_of_new_pages_does_not_show_the_passphrase() -> None:
    request = GeneratedRecoveryCheckRequest(
        documents=(Path("backup.pdf"),),
        passphrase=SECRET,
        base_inputs=RecoveryInputs(passphrase=SECRET),
    )

    assert SECRET not in repr(request)


@pytest.mark.parametrize(("task", "secret_fields"), SECRET_FIELDS)
def test_an_error_about_a_task_never_repeats_a_value(
    task: type[BaseModel], secret_fields: set[str]
) -> None:
    secrets = dict.fromkeys(secret_fields, SECRET)
    options = {"inputs": RecoveryInputs(**secrets)} if "inputs" in task.model_fields else secrets
    state = task(**options)
    credentials = getattr(state, "inputs", state)

    attempts: list[Callable[[], object]] = [
        # What was typed ends up in the wrong field, or in a wrong form.
        lambda: setattr(state, "config_path", [SECRET]),
        lambda: task.model_validate(SECRET),
        *(partial(setattr, credentials, name, [SECRET]) for name in secret_fields),
        # Something else is wrong while the task holds a secret.
        lambda: task(**options, config_path=1),
    ]
    if "design" in task.model_fields:
        attempts.append(lambda: task(**options, paper_size="A4", design="unknown"))
    for attempt in attempts:
        with pytest.raises(ValidationError) as refused:
            attempt()
        assert SECRET not in str(refused.value)
        assert SECRET not in repr(refused.value)
    with pytest.raises(ValidationError, match="extra_forbidden") as refused:
        task(unknown=SECRET)
    assert SECRET not in str(refused.value)
    assert SECRET not in repr(refused.value)
