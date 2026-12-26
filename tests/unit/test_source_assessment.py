"""What a task learns from its source files, and which problems of them stop it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ethernity.crypto.age_policy import RecoveryResourceLimitError
from ethernity.encoding.framing import Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.tasks import source_assessment
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import (
    assess_source_request,
    recovery_source_selection,
    source_freshness_status,
)
from ethernity.workflows.recovery.models import RecoveryUnlockStatus
from ethernity.workflows.recovery.source_state import LoadedRecoverySource
from ethernity.workflows.shared.inspection import BlockingIssue
from ethernity.workflows.shared.requests import RecoveryRequest

FRAME = Frame(
    version=1,
    frame_type=FrameType.MAIN_DOCUMENT,
    doc_id=b"\x12" * 8,
    index=0,
    total=1,
    data=b"payload",
)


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


@pytest.mark.parametrize(
    ("paths", "fingerprint", "allow_stale", "status"),
    [
        ([], None, False, "ready"),
        ([Path("backup.pdf")], "ab" * 32, False, "ready"),
        ([Path("backup.pdf")], None, True, "warning"),
        ([Path("backup.pdf")], None, False, "missing"),
    ],
)
def test_pages_need_an_answer_about_the_newest_version(
    paths: list[Path], fingerprint: str | None, allow_stale: bool, status: str
) -> None:
    assert (
        source_freshness_status(
            paths, expected_head_doc_hash=fingerprint, allow_stale_head=allow_stale
        )
        == status
    )


def test_a_locked_backup_is_identified_and_is_no_problem(monkeypatch: pytest.MonkeyPatch) -> None:
    inspection = _inspection(BlockingIssue("PASSPHRASE_REQUIRED", "unlock later"))
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: inspection)
    selection = recovery_source_selection(issue_section="source", scan_paths=[Path("backup.pdf")])
    assert selection is not None

    assessment = assess_source_request(selection.snapshot())

    assert assessment.issue is None


def test_every_kind_of_source_is_read_together(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[RecoveryRequest] = []

    def inspect(request: RecoveryRequest, **_options: object) -> SimpleNamespace:
        requests.append(request)
        return _inspection()

    monkeypatch.setattr(source_assessment, "inspect_recovery", inspect)
    selection = recovery_source_selection(
        issue_section="source",
        scan_paths=[Path("renamed.pdf")],
        recovery_text=encode_zbase32(encode_frame(FRAME)),
        recovery_text_file=Path("transcribed.txt"),
        payloads_file=Path("payloads.txt"),
    )
    assert selection is not None

    assessment = assess_source_request(selection.snapshot())

    assert selection.source_kind == "recovery_inputs"
    assert assessment.issue is None
    (request,) = requests
    assert request.scan_paths == (Path("renamed.pdf"),)
    assert request.frames == (FRAME,)
    assert request.recovery_text_file == Path("transcribed.txt")
    assert request.payloads_file == Path("payloads.txt")


def test_a_problem_of_the_source_stops_the_task_until_the_source_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inspection = _inspection(
        BlockingIssue("MAIN_DOCUMENTS_INVALID", "The supplied documents are incomplete.")
    )
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: inspection)
    state = AddFilesTaskState(
        source_paths=[Path("renamed-root.pdf")],
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new.txt")],
        passphrase="secret",
    )
    assert state.validate_task().ready

    state.assess_source()
    validation = state.validate_task()

    assert not validation.ready
    assert [(issue.code, issue.section) for issue in validation.issues] == [
        ("MAIN_DOCUMENTS_INVALID", "source")
    ]

    state.source_paths = [Path("different-scan.png")]
    assert state.current_source_assessment() is None
    assert state.validate_task().ready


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
    states = (
        AddFilesTaskState(
            source_paths=[Path("backup.pdf")],
            output_dir=Path("update-out"),
            allow_stale_head=True,
            input_paths=[Path("new.txt")],
            passphrase="secret",
        ),
        RestoreTaskState(
            source_paths=[Path("backup.pdf")],
            output_path=Path("restored"),
            passphrase="secret",
        ),
    )

    for state in states:
        assert state.current_source_assessment() is None
        state.validate_task()

    assert looks == []


def test_an_assessed_source_is_still_looked_at_each_time_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, looks: list[tuple[Path | None, ...]], tmp_path: Path
) -> None:
    monkeypatch.setattr(source_assessment, "inspect_recovery", lambda *_, **__: _inspection())
    page = tmp_path / "backup.png"
    page.write_bytes(b"first")
    state = RestoreTaskState(source_paths=[page], output_path=tmp_path / "restored")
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
    state = RestoreTaskState(
        source_paths=[tmp_path / "backup.pdf"],
        passphrase="test passphrase",
        output_path=tmp_path / "output",
    )
    assert state.validate_task().ready

    assessment = state.assess_source()

    assert assessment is not None
    assert assessment.issue is not None
    assert "cumulative scrypt work" in assessment.issue.message
    assert not state.validate_task().ready
