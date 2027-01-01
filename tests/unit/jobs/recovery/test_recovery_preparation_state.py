from pathlib import Path
from unittest.mock import Mock

import pytest

from ethernity.jobs.add_files import service
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery import frame_inputs
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.source_assessment import SourceAssessment


def _save_assessment(state: RestoreRequest) -> SourceAssessment:
    request = state.source_assessment_request()
    assert request is not None
    assessment = SourceAssessment(
        issue=JobIssue(code="SOURCE_INVALID", message="Invalid old input", section="source"),
    )
    assert state.store_source_assessment(request, assessment)
    return assessment


@pytest.mark.parametrize("change", ["edit", "replace", "delete"])
def test_source_file_changes_invalidate_assessment(tmp_path: Path, change: str) -> None:
    path = tmp_path / "input.txt"
    path.write_text("old input")
    state = RestoreRequest(inputs=RecoveryInputs(payloads_file=path))
    assessment = _save_assessment(state)
    assert state.current_source_assessment() is assessment
    if change == "edit":
        path.write_text("new input")
    elif change == "replace":
        replacement = tmp_path / "replacement.txt"
        replacement.write_text("new input")
        replacement.replace(path)
    else:
        path.unlink()
    assert state.current_source_assessment() is None
    assert all(issue.code != "SOURCE_INVALID" for issue in state.issues())


def test_directory_membership_invalidates_assessment(tmp_path: Path) -> None:
    state = RestoreRequest(inputs=RecoveryInputs(source_paths=[tmp_path]))
    _save_assessment(state)
    (tmp_path / "another.pdf").write_bytes(b"new document")
    assert state.current_source_assessment() is None


def test_switching_the_same_file_from_text_to_payloads_invalidates_assessment(tmp_path: Path):
    source = tmp_path / "input.txt"
    source.write_text("unchanged")
    state = RestoreRequest(inputs=RecoveryInputs(recovery_text_file=source))
    _save_assessment(state)

    state.inputs.recovery_text_file = None
    state.inputs.payloads_file = source

    assert state.current_source_assessment() is None


def test_pasted_text_is_parsed_once_across_source_selection_validation_and_execution(
    monkeypatch,
) -> None:
    parse = Mock(wraps=frame_inputs.frames_from_fallback_text)
    monkeypatch.setattr(frame_inputs, "frames_from_fallback_text", parse)
    state = RestoreRequest(inputs=RecoveryInputs(recovery_text="invalid recovery text"))
    state.source_selection()
    state.issues()
    state.source_selection()
    with pytest.raises(ValueError):
        state.validated_snapshot().inputs.parsed_recovery_text().require_frames()
    assert parse.call_count == 1
    state.inputs.recovery_text = "different invalid text"
    state.issues()
    assert parse.call_count == 2
    state.allow_unsigned = True
    state.issues()
    assert parse.call_count == 3


def test_review_config_copy_keeps_assessment_but_changed_config_invalidates_it(tmp_path) -> None:
    original = tmp_path / "config.toml"
    snapshot = tmp_path / "reviewed.toml"
    original.write_text("same configuration")
    snapshot.write_bytes(original.read_bytes())
    state = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[tmp_path / "input.pdf"]), config_path=original
    )
    assessment = _save_assessment(state)
    state.config_path = snapshot
    assert state.current_source_assessment() is assessment
    snapshot.write_text("changed configuration")
    assert state.current_source_assessment() is None


@pytest.mark.parametrize("change", ["config", "destination"])
def test_add_files_reuses_review_only_until_inputs_change(tmp_path, change, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text("old")
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[tmp_path / "backup.pdf"], passphrase="secret"),
        config_path=config,
        input_paths=[tmp_path / "new.txt"],
        allow_stale_head=True,
    )
    issue = JobIssue(code="REVIEW_FAILED", message="Old review")
    assess = Mock(return_value=service.AddFilesAssessment(request=state, issues=(issue,)))
    monkeypatch.setattr(service, "assess_add_files", assess)
    service.prepare_review(state)
    assert [issue.code for issue in state.issues()] == ["REVIEW_FAILED"]
    service.prepare_review(state)
    assess.assert_called_once()

    if change == "config":
        config.write_text("new")
    else:
        state.output_dir = tmp_path / "new-output"
    assert state.issues() == ()


def test_a_result_for_a_changed_source_is_not_stored(tmp_path):
    source = tmp_path / "payload.txt"
    source.write_text("old")
    state = RestoreRequest(inputs=RecoveryInputs(payloads_file=source))
    assessment = _save_assessment(state)
    request = state.source_assessment_request()
    assert request is not None
    source.write_text("changed")
    assert not state.store_source_assessment(request, assessment)
    assert state.current_source_assessment() is None
