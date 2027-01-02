"""What a task learns from its source files, and which problems of them stop it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from ethernity.crypto.age_policy import RecoveryResourceLimitError
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.recovery import source_assessment
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import frame, small_backup, write_codes

FRAME = frame(doc_id=b"\x12" * 8)


def test_a_locked_backup_is_identified_and_is_no_problem() -> None:
    state = RestoreRequest(inputs=RecoveryInputs(recovery_text=small_backup().original.text))
    assessment = state.assess_source()
    assert assessment is not None and assessment.issue is None
    assert not assessment.unlock_ready


def test_replacement_source_tracks_the_signature_file_and_its_role(tmp_path: Path) -> None:
    signature = tmp_path / "signature.txt"
    signature.write_bytes(b"first")
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(source_paths=[tmp_path / "backup.pdf"], auth_text_file=signature)
    )
    request = state.source_assessment_request()
    assert request is not None
    assert request.selection.inputs.auth_text_file == signature
    assert not request.selection.allow_unsigned
    assert state.store_source_assessment(request, source_assessment.SourceAssessment())

    state.inputs.auth_text_file = None
    state.inputs.auth_payloads_file = signature
    assert state.current_source_assessment() is None

    request = state.source_assessment_request()
    assert request is not None
    assert request.selection.inputs.auth_payloads_file == signature
    assert state.store_source_assessment(request, source_assessment.SourceAssessment())
    signature.write_bytes(b"new signature")
    assert state.current_source_assessment() is None


def test_a_stricter_policy_rejects_reuse_of_previously_parsed_unsigned_text() -> None:
    state = RestoreRequest(
        inputs=RecoveryInputs(recovery_text=encode_zbase32(encode_frame(FRAME))),
        allow_unsigned=True,
    )
    selection = state.source_selection()
    assert selection is not None
    assessment = source_assessment.assess_source_request(
        replace(selection, allow_unsigned=False).snapshot()
    )
    assert assessment.issue is not None
    assert "policy" in assessment.issue.message


def test_a_problem_of_the_source_stops_the_task_until_the_source_changes(tmp_path: Path) -> None:
    original = small_backup().original
    source = write_codes(tmp_path / "incomplete.txt", original.pages)
    state = AddFilesRequest(
        inputs=RecoveryInputs(payloads_file=source, passphrase="secret"),
        output_dir=tmp_path / "update-out",
        allow_stale_head=True,
        input_paths=[tmp_path / "new.txt"],
    )
    assert state.issues() == ()

    state.assess_source()
    assert [(issue.code, issue.section) for issue in state.issues()] == [
        ("AUTH_PAYLOAD_MISSING", "source")
    ]

    write_codes(source, original.signed)
    assert state.current_source_assessment() is None
    assert state.issues() == ()


def test_a_source_that_takes_too_much_work_to_unlock_stops_restore(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*_args: object, **_options: object) -> None:
        raise RecoveryResourceLimitError("cumulative scrypt work exceeds the recovery KDF budget")

    monkeypatch.setattr(source_assessment, "inspect_recovery", refuse)
    state = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[tmp_path / "backup.pdf"], passphrase="test passphrase"),
        output_path=tmp_path / "output",
    )
    assert state.issues() == ()

    assessment = state.assess_source()

    assert assessment is not None
    assert assessment.issue is not None
    assert "cumulative scrypt work" in assessment.issue.message
    assert assessment.issue in state.issues()
