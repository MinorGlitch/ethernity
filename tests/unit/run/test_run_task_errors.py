"""Expected task failures become command errors without hiding programming defects."""

from unittest.mock import patch

import pytest

from ethernity.core.execution_control import OperationCancelled
from ethernity.crypto.age_runtime import AgeError
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.qr.scan import QrScanError
from ethernity.security.resource_worker import DisposableWorkerError
from tests.support.commands import run_command


def _failing_backup(method, error, mode="--yes"):
    owner = service if method == "create_backup" else BackupRequest
    with patch.object(owner, method, side_effect=error):
        return run_command(["backup", "--input", "secret.txt", mode], expect=1)


def _case_id(value) -> str:
    return value.strip("-") if isinstance(value, str) else type(value).__name__


@pytest.mark.parametrize(
    ("method", "mode", "error"),
    [
        ("facts", "--yes", ValueError("Invalid task input.")),
        ("issues", "--yes", ValueError("Invalid task input.")),
        ("warnings", "--preview", ValueError("Invalid task input.")),
        ("create_backup", "--yes", ValueError("Invalid task input.")),
        ("create_backup", "--yes", OSError("Cannot write the destination.")),
        (
            "create_backup",
            "--yes",
            AddFilesError(code="UPDATE_INVALID", message="Invalid update."),
        ),
        ("create_backup", "--yes", AgeError(backend="test", detail="Encryption backend failed.")),
        ("create_backup", "--yes", QrScanError("Cannot scan the selected PDF.")),
        ("create_backup", "--yes", DisposableWorkerError("Recovery worker exceeded its limit.")),
    ],
    ids=_case_id,
)
def test_expected_task_failures_use_command_error(method, mode, error) -> None:
    result = _failing_backup(method, error, mode)

    assert isinstance(result.exception, SystemExit)
    assert f"Error: {error}" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("option", ["--input", "--input-dir"])
def test_real_missing_input_reports_its_path_without_writing(tmp_path, option) -> None:
    missing = tmp_path / "missing [input]"
    output = tmp_path / "output"
    result = run_command(["backup", option, missing, "--output-dir", output, "--yes"], expect=1)

    assert isinstance(result.exception, SystemExit)
    assert "Error:" in result.output
    assert "not found" in result.output
    assert repr(str(missing)) in result.output
    assert "Traceback" not in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("facts", TypeError("Invalid internal argument.")),
        ("issues", TypeError("Invalid internal argument.")),
        ("warnings", TypeError("Invalid internal argument.")),
        ("create_backup", TypeError("Invalid internal argument.")),
        ("create_backup", AssertionError("Broken invariant.")),
        ("create_backup", KeyError("missing_internal_field")),
        ("create_backup", RuntimeError("Unexpected internal state.")),
    ],
    ids=_case_id,
)
def test_unexpected_errors_propagate_unchanged(method, error) -> None:
    with pytest.raises(type(error)) as raised:
        _failing_backup(method, error)
    assert raised.value is error


def test_a_keyboard_interrupt_aborts_the_command() -> None:
    result = _failing_backup("create_backup", KeyboardInterrupt())
    assert "Aborted!" in result.output
    assert "Error:" not in result.output


def test_cooperative_cancellation_propagates_unchanged() -> None:
    error = OperationCancelled()
    with pytest.raises(OperationCancelled) as raised:
        _failing_backup("create_backup", error)
    assert raised.value is error


def test_preview_with_blocking_errors_fails_after_showing_them() -> None:
    result = run_command(["backup", "--preview"], expect=1)

    assert "Documents to create" in result.stdout
    assert result.stderr == "Error: Backup is not ready.\n"
