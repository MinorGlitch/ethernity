"""Failure provenance survives wording changes and adapter boundaries."""

from __future__ import annotations

import pytest

from ethernity.core.failures import FailureInfo, FailureStage
from ethernity.crypto.age_runtime import AgeError, PassphraseAuthenticationError
from ethernity.tasks.models import TaskIssue, TaskValidation, TaskValidationError
from ethernity.workflows.execution import WorkflowExecutionError
from ethernity.workflows.shared.events import CommandError
from ethernity.workflows.shared.failures import failure_from_exception


@pytest.mark.parametrize("message", ["Something failed.", "decrypt signature destination password"])
@pytest.mark.parametrize(
    "stage",
    [
        FailureStage.SOURCE,
        FailureStage.OUTPUT,
        FailureStage.UNLOCK,
        FailureStage.AUTHENTICATION,
        FailureStage.SELECTION,
    ],
)
def test_failure_keeps_its_stage_whatever_the_message_says(
    message: str, stage: FailureStage
) -> None:
    error = WorkflowExecutionError(code="SPECIFIC_FAILURE", message=message, stage=stage)
    assert failure_from_exception(error) == FailureInfo("SPECIFIC_FAILURE", stage)


def test_unknown_error_copy_cannot_choose_a_stage() -> None:
    error = RuntimeError("destination decrypt signature passphrase")
    assert failure_from_exception(error).stage is None


def test_phase_is_a_machine_identifier_not_a_display_label() -> None:
    error = OSError("no location or action mentioned")
    assert failure_from_exception(error, phase="write").stage == FailureStage.OUTPUT
    assert failure_from_exception(error, phase="Writing files").stage is None


def test_specific_failure_survives_generic_wrapper_and_phase() -> None:
    cause = PassphraseAuthenticationError(AgeError(backend="test", detail="renamed explanation"))
    wrapper = WorkflowExecutionError(code="RUNTIME_ERROR", message="worker stopped")
    wrapper.__cause__ = cause
    failure = failure_from_exception(wrapper, phase="write")
    assert failure == FailureInfo("PASSPHRASE_AUTH_FAILED", FailureStage.UNLOCK)


def test_explicit_command_stage_survives_adapter() -> None:
    error = CommandError("INVALID_INPUT", "renamed explanation", stage=FailureStage.SELECTION)
    wrapper = WorkflowExecutionError(
        code=error.code, message="adapter", details=dict(error.details)
    )
    wrapper.__cause__ = error
    assert failure_from_exception(wrapper) == FailureInfo("INVALID_INPUT", FailureStage.SELECTION)


def test_task_validation_uses_first_blocking_issue_and_retains_its_section() -> None:
    validation = TaskValidation(
        sections=(),
        issues=(
            TaskIssue(code="NOTICE", message="destination", severity="warning", section="output"),
            TaskIssue(code="INVALID_POLICY", message="anything", section="signature"),
        ),
    )
    with pytest.raises(TaskValidationError) as raised:
        validation.require_ready("not ready")
    assert raised.value.section == "signature"
    assert failure_from_exception(raised.value, phase="write").code == "INVALID_POLICY"
