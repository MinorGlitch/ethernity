"""Replacement review and execution require the same unused destination."""

from pathlib import Path

import pytest

from ethernity.jobs.replace import service
from ethernity.jobs.replace.request import (
    ReplacementRecoveryRequest,
)
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.session import RecoverySession
from ethernity.jobs.shared.recovery_sheets import require_unused_sheet_folder
from tests.support.commands import run_command


def _state(output: Path | None) -> ReplacementRecoveryRequest:
    return ReplacementRecoveryRequest(
        inputs=RecoveryInputs(source_paths=[Path("scan.pdf")], passphrase="secret"),
        allow_stale_head=True,
        output_dir=output,
    )


@pytest.mark.parametrize("kind", ["empty", "populated", "file", "symlink", "dangling"])
def test_existing_destination_blocks_review_and_execution(tmp_path, kind, monkeypatch) -> None:
    output = tmp_path / "replacement"
    if kind in {"empty", "populated"}:
        output.mkdir()
        if kind == "populated":
            (output / "keep.txt").write_text("original")
    elif kind == "file":
        output.write_text("original")
    else:
        target = tmp_path / "target"
        if kind == "symlink":
            target.mkdir()
        try:
            output.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("Symlink creation unavailable")

    state = _state(output)
    (issue,) = state.issues()

    assert issue.code == "REPLACE_RECOVERY_OUTPUT_EXISTS"
    assert issue.severity == "error"
    assert issue.section == "output"
    assert "output directory already exists" in issue.message
    assert "choose a new folder" in issue.message
    assert not any(warning.section == "output" for warning in state.warnings())
    assert not any("may be replaced" in warning.message for warning in state.warnings())

    with pytest.raises(ValueError) as workflow_error:
        require_unused_sheet_folder(output)
    assert str(workflow_error.value) == issue.message

    monkeypatch.setattr(
        RecoverySession,
        "load",
        lambda *_a, **_kw: pytest.fail("Blocked destination reached source loading"),
    )
    with pytest.raises(JobValidationError) as task_error:
        service.replace_recovery_docs(state)
    assert task_error.value.code == issue.code
    assert task_error.value.section == "output"
    if kind == "empty":
        assert not list(output.iterdir())
    elif kind == "populated":
        assert (output / "keep.txt").read_text() == "original"
    elif kind == "file":
        assert output.read_text() == "original"


def test_unused_destination_is_ready_without_creating_directories(tmp_path) -> None:
    output = tmp_path / "new-parent" / "replacement"
    state = _state(output)

    assert state.issues() == ()
    assert require_unused_sheet_folder(output) == output
    assert not output.parent.exists()
    output.parent.mkdir()
    output.mkdir()
    assert state.issues()[0].code == "REPLACE_RECOVERY_OUTPUT_EXISTS"


def test_home_relative_destination_uses_workflow_normalization(tmp_path, set_home) -> None:
    set_home(tmp_path)
    output = tmp_path / "replacement"
    output.mkdir()

    assert _state(Path("~/replacement")).issues()[0].code == "REPLACE_RECOVERY_OUTPUT_EXISTS"


def test_missing_destination_remains_missing() -> None:
    (issue,) = _state(None).issues()
    assert issue.code == "REPLACE_RECOVERY_OUTPUT_REQUIRED"
    assert issue.section == "output"


@pytest.mark.parametrize("mode", ["--preview", "--yes"])
def test_command_reports_conflict_before_execution(tmp_path, monkeypatch, mode) -> None:
    output = tmp_path / "replacement"
    output.mkdir()
    (output / "keep.txt").write_text("original")
    monkeypatch.setattr(
        service,
        "replace_recovery_docs",
        lambda _state: pytest.fail("Blocked command reached execution"),
    )
    result = run_command(
        [
            "replace-recovery-docs",
            "--scan",
            "scan.pdf",
            "--passphrase",
            "secret",
            "--allow-stale-head",
            "--output-dir",
            output,
            mode,
        ],
        expect=1,
    )

    message = " ".join(result.output.split())
    assert "Error: Replace recovery documents is not ready." in message
    assert "choose a new folder" in message
    assert "may be replaced" not in message
    assert (output / "keep.txt").read_text() == "original"
