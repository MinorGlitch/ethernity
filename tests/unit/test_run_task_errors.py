"""Expected task failures become command errors without hiding programming defects."""

import errno

import pytest

from ethernity.core.execution_control import OperationCancelled
from ethernity.crypto.age_runtime import AgeError
from ethernity.jobs.add_files.errors import AddFilesWorkflowError
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.qr.scan import QrScanError
from ethernity.security.resource_worker import DisposableWorkerError
from tests.support.commands import run_command


@pytest.fixture
def failing_backup(monkeypatch):
    def invoke(method, error, mode="--yes"):
        def fail(_self, **_kwargs):
            raise error

        owner = service if method == "create_backup" else BackupRequest
        monkeypatch.setattr(owner, method, fail)
        return run_command(["backup", "--input", "secret.txt", mode], expect=1)

    return invoke


def _case_id(value) -> str:
    return value.strip("-") if isinstance(value, str) else type(value).__name__


@pytest.mark.parametrize(
    ("method", "mode", "error"),
    [
        ("facts", "--yes", ValueError("Invalid task input.")),
        ("issues", "--yes", ValueError("Invalid task input.")),
        ("warnings", "--preview", ValueError("Invalid task input.")),
        ("create_backup", "--yes", ValueError("Invalid task input.")),
        (
            "create_backup",
            "--yes",
            FileNotFoundError(errno.ENOENT, "input file not found", "missing.txt"),
        ),
        ("create_backup", "--yes", PermissionError("Cannot read the selected file.")),
        ("create_backup", "--yes", OSError("Cannot write the destination.")),
        (
            "create_backup",
            "--yes",
            AddFilesWorkflowError(code="UPDATE_INVALID", message="Invalid update."),
        ),
        ("create_backup", "--yes", AgeError(backend="test", detail="Encryption backend failed.")),
        ("create_backup", "--yes", QrScanError("Cannot scan the selected PDF.")),
        ("create_backup", "--yes", DisposableWorkerError("Recovery worker exceeded its limit.")),
    ],
    ids=_case_id,
)
def test_expected_task_failures_use_command_error(failing_backup, method, mode, error) -> None:
    result = failing_backup(method, error, mode)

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
        ("create_backup", KeyboardInterrupt()),
    ],
    ids=_case_id,
)
def test_unexpected_errors_and_interrupts_are_not_command_failures(
    failing_backup, method, error
) -> None:
    result = failing_backup(method, error)

    if isinstance(error, KeyboardInterrupt):
        assert "Aborted!" in result.output
    else:
        assert result.exception is error
    assert "Error:" not in result.output


def test_cooperative_cancellation_propagates_unchanged(failing_backup) -> None:
    error = OperationCancelled()
    with pytest.raises(OperationCancelled) as raised:
        failing_backup("create_backup", error)
    assert raised.value is error


def test_preview_with_blocking_errors_fails_after_showing_them() -> None:
    result = run_command(["backup", "--preview"], expect=1)

    assert "Error: Backup is not ready." in result.output
    assert "Documents to create" in result.output


def test_preview_of_a_ready_task_succeeds_without_executing(monkeypatch) -> None:
    monkeypatch.setattr(
        service, "create_backup", lambda _state: pytest.fail("Preview reached execution")
    )

    result = run_command(["backup", "--input", "secret.txt", "--preview"])

    assert "Error:" not in result.output
