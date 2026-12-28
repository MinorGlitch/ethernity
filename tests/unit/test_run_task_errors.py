"""Expected task failures become command errors without hiding programming defects."""

import errno

import pytest
from click.testing import CliRunner

from ethernity.core.execution_control import OperationCancelled
from ethernity.crypto.age_runtime import AgeError
from ethernity.qr.scan import QrScanError
from ethernity.run.cli import cli
from ethernity.security.resource_worker import DisposableWorkerError
from ethernity.tasks.backup import BackupTaskState
from ethernity.workflows.add_files.errors import AddFilesWorkflowError
from ethernity.workflows.execution import WorkflowExecutionError


@pytest.fixture(autouse=True)
def _without_user_config(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def failing_backup(monkeypatch):
    def invoke(method, error, mode="--yes"):
        def fail(_self, **_kwargs):
            raise error

        monkeypatch.setattr(BackupTaskState, method, fail, raising=False)
        return CliRunner().invoke(cli, ["backup", "--input", "secret.txt", mode])

    return invoke


def _case_id(value) -> str:
    return value.strip("-") if isinstance(value, str) else type(value).__name__


@pytest.mark.parametrize(
    ("method", "mode", "error"),
    [
        ("prepare_review", "--yes", ValueError("Invalid task input.")),
        ("validate_task", "--yes", ValueError("Invalid task input.")),
        ("preview", "--preview", ValueError("Invalid task input.")),
        ("execute", "--yes", ValueError("Invalid task input.")),
        (
            "execute",
            "--yes",
            FileNotFoundError(errno.ENOENT, "input file not found", "missing.txt"),
        ),
        ("execute", "--yes", PermissionError("Cannot read the selected file.")),
        ("execute", "--yes", OSError("Cannot write the destination.")),
        (
            "execute",
            "--yes",
            WorkflowExecutionError(code="SOURCE_INVALID", message="Invalid source."),
        ),
        (
            "execute",
            "--yes",
            AddFilesWorkflowError(code="UPDATE_INVALID", message="Invalid update."),
        ),
        ("execute", "--yes", AgeError(backend="test", detail="Encryption backend failed.")),
        ("execute", "--yes", QrScanError("Cannot scan the selected PDF.")),
        ("execute", "--yes", DisposableWorkerError("Recovery worker exceeded its limit.")),
    ],
    ids=_case_id,
)
def test_expected_task_failures_use_command_error(failing_backup, method, mode, error) -> None:
    result = failing_backup(method, error, mode)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert f"Error: {error}" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("option", ["--input", "--input-dir"])
def test_real_missing_input_reports_its_path_without_writing(tmp_path, option) -> None:
    missing = tmp_path / "missing [input]"
    output = tmp_path / "output"
    result = CliRunner().invoke(
        cli, ["backup", option, str(missing), "--output-dir", str(output), "--yes"]
    )

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Error:" in result.output
    assert "not found" in result.output
    assert repr(str(missing)) in result.output
    assert "Traceback" not in result.output
    assert not output.exists()


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("prepare_review", TypeError("Invalid internal argument.")),
        ("validate_task", TypeError("Invalid internal argument.")),
        ("preview", TypeError("Invalid internal argument.")),
        ("execute", TypeError("Invalid internal argument.")),
        ("execute", AssertionError("Broken invariant.")),
        ("execute", KeyError("missing_internal_field")),
        ("execute", RuntimeError("Unexpected internal state.")),
        ("execute", KeyboardInterrupt()),
    ],
    ids=_case_id,
)
def test_unexpected_errors_and_interrupts_are_not_command_failures(
    failing_backup, method, error
) -> None:
    result = failing_backup(method, error)

    assert result.exit_code != 0
    if isinstance(error, KeyboardInterrupt):
        assert "Aborted!" in result.output
    else:
        assert result.exception is error
    assert "Error:" not in result.output


def test_cooperative_cancellation_propagates_unchanged(failing_backup) -> None:
    error = OperationCancelled()
    with pytest.raises(OperationCancelled) as raised:
        failing_backup("execute", error)
    assert raised.value is error


def test_preview_with_blocking_errors_fails_after_showing_them() -> None:
    result = CliRunner().invoke(cli, ["backup", "--preview"])

    assert result.exit_code == 1
    assert "Error: Backup is not ready." in result.output
    assert "Documents to create" in result.output


def test_preview_of_a_ready_task_succeeds_without_executing(monkeypatch) -> None:
    monkeypatch.setattr(
        BackupTaskState, "execute", lambda _state: pytest.fail("Preview reached execution")
    )

    result = CliRunner().invoke(cli, ["backup", "--input", "secret.txt", "--preview"])

    assert result.exit_code == 0
    assert "Error:" not in result.output
