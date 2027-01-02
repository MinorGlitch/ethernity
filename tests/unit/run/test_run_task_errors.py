"""Expected task failures become command errors without hiding programming defects."""

from unittest.mock import patch

import pytest

from ethernity.core.execution_control import OperationCancelled
from ethernity.crypto.age_runtime import AgeError
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.backup import service
from ethernity.qr.scan import QrScanError
from ethernity.security.resource_worker import DisposableWorkerError
from tests.support.commands import run_command


def _failing_backup(error: BaseException):
    with patch.object(service, "create_backup", side_effect=error):
        return run_command(["backup", "--input", "secret.txt", "--yes"], expect=1)


@pytest.mark.parametrize(
    "error",
    [
        ValueError("Invalid task input."),
        OSError("Cannot write the destination."),
        AddFilesError(code="UPDATE_INVALID", message="Invalid update."),
        AgeError(backend="test", detail="Encryption backend failed."),
        QrScanError("Cannot scan the selected PDF."),
        DisposableWorkerError("Recovery worker exceeded its limit."),
    ],
    ids=lambda error: type(error).__name__,
)
def test_expected_task_failures_become_command_errors(error: Exception) -> None:
    result = _failing_backup(error)
    assert result.stderr == f"Error: {error}\n"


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
    "error",
    [
        TypeError("Invalid internal argument."),
        AssertionError("Broken invariant."),
        KeyError("missing_internal_field"),
        RuntimeError("Unexpected internal state."),
        OperationCancelled(),
    ],
    ids=lambda error: type(error).__name__,
)
def test_unexpected_errors_and_cancellation_propagate_unchanged(error: BaseException) -> None:
    with pytest.raises(type(error)) as raised:
        _failing_backup(error)
    assert raised.value is error


def test_a_keyboard_interrupt_aborts_the_command() -> None:
    result = _failing_backup(KeyboardInterrupt())
    assert "Aborted!" in result.output
    assert "Error:" not in result.output


def test_preview_with_blocking_errors_fails_after_showing_them() -> None:
    result = run_command(["backup", "--preview"], expect=1)

    assert "Documents to create" in result.stdout
    assert result.stderr == "Error: Backup is not ready.\n"
