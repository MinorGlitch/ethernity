"""What a task learns from its source files, and which problems of them stop it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from ethernity.crypto.age_policy import RecoveryResourceLimitError
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.restore.service import RestoreRequest
from ethernity.jobs.shared.inspection import BlockingIssue
from ethernity.jobs.shared.recovery import source_assessment
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.models import RecoveryUnlockStatus
from ethernity.jobs.shared.recovery.source_state import LoadedRecoverySource
from tests.support.backups import frame

FRAME = frame(doc_id=b"\x12" * 8)


def _inspection(*issues: BlockingIssue) -> SimpleNamespace:
    """One backup document that is still locked, with these problems."""

    return SimpleNamespace(
        loaded_source=LoadedRecoverySource((FRAME,), (), (), None, None),
        auth_frames=(),
        doc_id=FRAME.doc_id,
        doc_hash=b"\x12" * 32,
        decoded_import_session=None,
        unlock=RecoveryUnlockStatus(
            mode="missing",
            passphrase_provided=False,
            validated_shard_count=0,
            required_shard_threshold=None,
            satisfied=False,
        ),
        blocking_issues=issues,
    )


def test_a_locked_backup_is_identified_and_is_no_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    inspection = _inspection(BlockingIssue("PASSPHRASE_REQUIRED", "unlock later"))
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: inspection)
    assessment = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[Path("backup.pdf")])
    ).assess_source()

    assert assessment is not None
    assert assessment.issue is None


def test_every_kind_of_source_is_read_together(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[RecoveryInputs] = []

    def inspect(request: RecoveryInputs, **_options: object) -> SimpleNamespace:
        requests.append(request)
        return _inspection()

    monkeypatch.setattr(source_assessment, "inspect_recovery", inspect)
    state = RestoreRequest(
        inputs=RecoveryInputs(
            source_paths=[Path("renamed.pdf")],
            recovery_text=encode_zbase32(encode_frame(FRAME)),
            recovery_text_file=Path("transcribed.txt"),
            payloads_file=Path("payloads.txt"),
        ),
    )

    assessment = state.assess_source()

    assert assessment is not None
    assert assessment.issue is None
    (request,) = requests
    assert request.source_paths == [Path("renamed.pdf")]
    assert request.parsed_recovery_text().require_frames() == (FRAME,)
    assert request.recovery_text_file == Path("transcribed.txt")
    assert request.payloads_file == Path("payloads.txt")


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


def test_a_problem_of_the_source_stops_the_task_until_the_source_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inspection = _inspection(
        BlockingIssue("MAIN_DOCUMENTS_INVALID", "The supplied documents are incomplete.")
    )
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: inspection)
    state = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("renamed-root.pdf")], passphrase="secret"),
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new.txt")],
    )
    assert state.issues() == ()

    state.assess_source()
    assert [(issue.code, issue.section) for issue in state.issues()] == [
        ("MAIN_DOCUMENTS_INVALID", "source")
    ]

    state.inputs.source_paths = [Path("different-scan.png")]
    assert state.current_source_assessment() is None
    assert state.issues() == ()


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path | None, ...]]:
    """Every time the files of a source are looked at to tell whether they changed."""

    seen: list[tuple[Path | None, ...]] = []
    look = source_assessment.source_files_version

    def noted(paths):
        paths = tuple(paths)
        seen.append(paths)
        return look(paths)

    monkeypatch.setattr(source_assessment, "source_files_version", noted)
    return seen


def test_a_source_that_was_never_assessed_is_not_looked_at_to_check_a_task(
    looks: list[tuple[Path | None, ...]],
) -> None:
    update = AddFilesRequest(
        inputs=RecoveryInputs(source_paths=[Path("backup.pdf")], passphrase="secret"),
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new.txt")],
    )
    restore = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[Path("backup.pdf")], passphrase="secret"),
        output_path=Path("restored"),
    )

    for state in (update, restore):
        assert state.current_source_assessment() is None
        state.issues()

    assert looks == []


def test_an_assessed_source_is_still_looked_at_each_time_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, looks: list[tuple[Path | None, ...]], tmp_path: Path
) -> None:
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: _inspection())
    page = tmp_path / "backup.png"
    page.write_bytes(b"first")
    state = RestoreRequest(
        inputs=RecoveryInputs(source_paths=[page]), output_path=tmp_path / "restored"
    )
    state.assess_source()
    assert state.current_source_assessment() is not None

    before = len(looks)
    page.write_bytes(b"changed and longer")

    assert state.current_source_assessment() is None
    assert len(looks) == before + 1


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
