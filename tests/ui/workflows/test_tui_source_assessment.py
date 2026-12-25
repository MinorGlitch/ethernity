from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ethernity.app.application import EthernityApp
from ethernity.app.workflow_registry import build_document_workflow
from ethernity.app.workflow_state import WorkflowUiState
from ethernity.encoding.framing import Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.presentation.models import SourceBodyPresentation, SummaryPresentation
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.source_assessment import (
    SourceAssessment,
    assess_source_request,
    recovery_source_selection,
    source_freshness_status,
)
from ethernity.workflows.recovery.models import RecoveryUnlockStatus
from ethernity.workflows.recovery.source_state import LoadedRecoverySource
from ethernity.workflows.shared.inspection import BlockingIssue
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_condition


def _missing_unlock() -> RecoveryUnlockStatus:
    return RecoveryUnlockStatus(
        mode="missing",
        passphrase_provided=False,
        validated_shard_count=0,
        required_shard_threshold=None,
        satisfied=False,
    )


def test_source_freshness_status_preserves_scan_policy() -> None:
    scans = [Path("backup.pdf")]

    assert (
        source_freshness_status([], expected_head_doc_hash=None, allow_stale_head=False) == "ready"
    )
    assert (
        source_freshness_status(scans, expected_head_doc_hash="ab" * 32, allow_stale_head=False)
        == "ready"
    )
    assert (
        source_freshness_status(scans, expected_head_doc_hash=None, allow_stale_head=True)
        == "warning"
    )
    assert (
        source_freshness_status(scans, expected_head_doc_hash=None, allow_stale_head=False)
        == "missing"
    )


def test_recovery_source_assessment_exposes_identity_and_document_count(monkeypatch) -> None:
    request = recovery_source_selection(
        issue_section="source",
        scan_paths=[Path("backup.pdf")],
    )
    assert request is not None
    inspection = SimpleNamespace(
        loaded_source=LoadedRecoverySource(
            (SimpleNamespace(frame_type=FrameType.MAIN_DOCUMENT, doc_id=b"\x12" * 8),),
            (),
            (),
            None,
            None,
        ),
        main_frames=(),
        auth_frames=(),
        doc_id=b"\x12" * 8,
        doc_hash=b"\x12" * 32,
        decoded_import_session=None,
        unlock=_missing_unlock(),
        blocking_issues=(BlockingIssue("PASSPHRASE_REQUIRED", "unlock later"),),
    )
    monkeypatch.setattr(
        "ethernity.tasks.source_assessment.inspect_recovery",
        lambda _request, **_kwargs: inspection,
    )

    assessment = assess_source_request(request.snapshot())

    assert assessment.backup_identity == "12" * 8
    assert assessment.version_summary == "1 backup document found"
    assert assessment.issue is None


def test_mixed_source_assessment_preserves_every_document_carrier(monkeypatch) -> None:
    frame = Frame(
        version=1,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=b"\x12" * 8,
        index=0,
        total=1,
        data=b"payload",
    )
    request = recovery_source_selection(
        issue_section="source",
        scan_paths=[Path("renamed.pdf")],
        recovery_text=encode_zbase32(encode_frame(frame)),
        recovery_text_file=Path("transcribed.txt"),
        payloads_file=Path("payloads.txt"),
    )
    calls = []

    def inspect_recovery(recovery_request, *, session):
        calls.append(recovery_request)
        return SimpleNamespace(
            loaded_source=LoadedRecoverySource((frame,), (), (), None, None),
            main_frames=(),
            auth_frames=(),
            doc_id=frame.doc_id,
            doc_hash=b"\x12" * 32,
            decoded_import_session=None,
            unlock=_missing_unlock(),
            blocking_issues=(),
        )

    monkeypatch.setattr("ethernity.tasks.source_assessment.inspect_recovery", inspect_recovery)
    assert request is not None

    assessment = assess_source_request(request.snapshot())

    assert request.source_kind == "recovery_inputs"
    assert assessment.source_label == "Backup documents"
    assert assessment.issue is None
    assert len(calls) == 1
    assert calls[0].scan_paths == (Path("renamed.pdf"),)
    assert calls[0].frames == (frame,)
    assert calls[0].recovery_text_file == Path("transcribed.txt")
    assert calls[0].payloads_file == Path("payloads.txt")


def test_add_files_assessment_error_blocks_the_source_section(monkeypatch) -> None:
    inspection = SimpleNamespace(
        loaded_source=LoadedRecoverySource(
            (SimpleNamespace(frame_type=FrameType.MAIN_DOCUMENT, doc_id=b"\xab" * 8),),
            (),
            (),
            None,
            None,
        ),
        main_frames=(),
        auth_frames=(),
        doc_id=b"\xab" * 8,
        doc_hash=b"\xab" * 32,
        decoded_import_session=None,
        unlock=_missing_unlock(),
        blocking_issues=(
            BlockingIssue("MAIN_DOCUMENTS_INVALID", "The supplied documents are incomplete."),
        ),
    )
    monkeypatch.setattr(
        "ethernity.tasks.source_assessment.inspect_recovery",
        lambda _args, **_kwargs: inspection,
    )
    state = AddFilesTaskState(
        source_paths=[Path("renamed-root.pdf")],
        output_dir=Path("update-out"),
        allow_stale_head=True,
        input_paths=[Path("new.txt")],
        passphrase="secret",
    )

    assessment = state.assess_source()
    validation = state.validate_task()

    assert assessment is not None
    assert assessment.backup_identity == "ab" * 8
    assert assessment.version_summary == "1 backup document found"
    assert assessment.issue is not None
    assert any(issue.code == "MAIN_DOCUMENTS_INVALID" for issue in validation.issues)

    state.source_paths = [Path("different-scan.png")]
    assert state.current_source_assessment() is None
    assert all(issue.code != "MAIN_DOCUMENTS_INVALID" for issue in state.validate_task().issues)


def test_source_presentation_shows_document_details_errors_and_loading(monkeypatch) -> None:
    state = RestoreTaskState(source_paths=[Path("scan.pdf")])
    monkeypatch.setattr(
        "ethernity.tasks.source_assessment.assess_source_request",
        lambda request: SourceAssessment(
            source_kind=request.source_kind,
            source_label=request.source_label,
            source_summary=request.source_summary,
            backup_identity="cafe1234",
            version_summary="2 backup documents found",
            issue=TaskIssue(
                code="SOURCE_INVALID",
                message="The selected pages do not form one recoverable backup.",
                section="source",
            ),
        ),
    )
    state.assess_source()
    ui_state = WorkflowUiState.start("source", "unlock", "target", "destination")
    ui_state.touch("source")
    validation = state.validate_task()

    workflow = build_document_workflow(
        task="restore",
        state=state,
        validation=validation,
        ui_state=ui_state,
        review_summary=SummaryPresentation(title="", items=(), blockers=(), warnings=()),
        review_label="Review restore",
    )

    assert workflow is not None
    body = workflow.steps[0].body
    assert isinstance(body, SourceBodyPresentation)
    assert body.assessment is not None
    assert body.assessment.backup_identity == "cafe1234"
    assert body.assessment.version_summary == "2 backup documents found"
    assert body.notice is not None
    assert body.notice.tone == "error"
    assert workflow.active_step == workflow.steps[0].key
    assert workflow.steps[0].severity == "error"
    assessment_message = "The selected pages do not form one recoverable backup."
    presented_messages = (
        body.notice.message,
        *(step.issue.message for step in workflow.steps if step.issue is not None),
    )
    assert presented_messages.count(assessment_message) == 1

    ui_state.source_assessment_loading = True
    loading_workflow = build_document_workflow(
        task="restore",
        state=state,
        validation=validation,
        ui_state=ui_state,
        review_summary=SummaryPresentation(title="", items=(), blockers=(), warnings=()),
        review_label="Review restore",
    )
    assert loading_workflow is not None
    assert isinstance(loading_workflow.steps[0].body, SourceBodyPresentation)
    assert loading_workflow.steps[0].body.loading


def test_source_mutation_runs_assessment_in_background(monkeypatch) -> None:
    def assess(request) -> SourceAssessment:
        return SourceAssessment(
            source_kind=request.source_kind,
            source_label=request.source_label,
            source_summary=request.source_summary,
            backup_identity="deadcafe",
            version_summary="1 backup document found",
        )

    monkeypatch.setattr(
        "ethernity.tasks.source_assessment.assess_source_request",
        assess,
    )

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 36)) as pilot:
            await pilot.press("2")
            app._apply_restore_sources_picked((Path("scan.pdf"),))
            assert app.workflow_ui_states["restore"].source_assessment_loading

            await pilot.pause()

            assessment = app.restore_state.current_source_assessment()
            assert assessment is not None
            assert assessment.backup_identity == "deadcafe"
            assert not app.workflow_ui_states["restore"].source_assessment_loading

    asyncio.run(run())


def test_shutdown_during_source_assessment_does_not_refresh_removed_widgets(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()

    def assess(request) -> SourceAssessment:
        started.set()
        assert release.wait(timeout=10)
        return SourceAssessment(
            source_kind=request.source_kind,
            source_label=request.source_label,
            source_summary=request.source_summary,
        )

    monkeypatch.setattr("ethernity.tasks.source_assessment.assess_source_request", assess)

    async def run() -> None:
        app = EthernityApp()
        try:
            async with run_app_test(app, size=(120, 36)) as pilot:
                await pilot.press("2")
                app._apply_restore_sources_picked((Path("scan.pdf"),))
                await wait_for_condition(pilot, started.is_set, "source assessment to start")
                assert app.workflow_ui_states["restore"].source_assessment_loading
            assert not app.workflow_ui_states["restore"].source_assessment_loading
        finally:
            release.set()

    asyncio.run(run())


def test_programmatic_auth_select_sync_does_not_start_source_assessment() -> None:
    async def run() -> None:
        app = EthernityApp(
            restore_state=RestoreTaskState(
                source_paths=[Path("scan.pdf")],
                passphrase="secret",
                output_path=Path("recovered"),
            )
        )
        async with run_app_test(app, size=(120, 36)) as pilot:
            await pilot.press("2")
            ui_state = app.workflow_ui_states["restore"]
            ui_state.activate("destination")
            app.refresh_task_view()
            await pilot.pause()

            assert ui_state.active_step == "destination"
            assert not ui_state.source_assessment_loading

    asyncio.run(run())


def test_destination_remains_editable_while_source_is_loading() -> None:
    state = RestoreTaskState(
        source_paths=[Path("scan.pdf")],
        passphrase="secret",
        output_path=Path("recovered"),
    )
    ui_state = WorkflowUiState.start("source", "unlock", "target", "destination")
    ui_state.activate("destination")
    ui_state.source_assessment_loading = True

    workflow = build_document_workflow(
        task="restore",
        state=state,
        validation=state.validate_task(),
        ui_state=ui_state,
        review_summary=SummaryPresentation(title="", items=(), blockers=(), warnings=()),
        review_label="Review restore",
    )

    assert workflow is not None
    assert workflow.active_step == "destination"
    assert ui_state.active_step == "destination"
    assert next(step for step in workflow.steps if step.key == "destination").visible
    assert isinstance(workflow.steps[0].body, SourceBodyPresentation)
    assert workflow.steps[0].body.loading


def test_replaced_assessment_cannot_publish_over_current_source(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def assess(request) -> SourceAssessment:
        source = request.scan_paths[0].name
        calls.append(source)
        if source == "old.pdf":
            started.set()
            assert release.wait(timeout=10)
            finished.set()
        return SourceAssessment(
            source_kind=request.source_kind,
            source_label=request.source_label,
            source_summary=request.source_summary,
            backup_identity=source,
        )

    monkeypatch.setattr("ethernity.tasks.source_assessment.assess_source_request", assess)

    async def run() -> None:
        app = EthernityApp()
        try:
            async with run_app_test(app, size=(120, 36)) as pilot:
                await pilot.press("2")
                app._apply_restore_sources_picked((Path("old.pdf"),))
                await wait_for_condition(pilot, started.is_set, "old assessment to start")
                app._apply_restore_sources_picked((Path("old.pdf"),))
                app._apply_restore_sources_picked((Path("current.pdf"),))
                await wait_for_condition(
                    pilot,
                    lambda: app.restore_state.current_source_assessment() is not None,
                    "current assessment to finish",
                )
                release.set()
                await wait_for_condition(pilot, finished.is_set, "old assessment to return")
                await pilot.pause()
                result = app.restore_state.current_source_assessment()
                assert result is not None and result.backup_identity == "current.pdf"
                assert calls == ["old.pdf", "current.pdf"]
                assert not app.workflow_ui_states["restore"].source_assessment_loading
        finally:
            release.set()

    asyncio.run(run())


def test_refresh_reads_each_source_revision_once(tmp_path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "page.pdf").write_bytes(b"source")
    config = tmp_path / "config.toml"
    config.write_text("config")

    async def run() -> None:
        app = EthernityApp()
        async with run_app_test(app, size=(120, 36)) as pilot:
            await pilot.press("2")
            app.restore_state = RestoreTaskState(source_paths=[source], config_path=config)
            ui_thread = threading.get_ident()
            walk_threads = []
            original_walk = os.walk

            def track_walk(*args, **kwargs):
                walk_threads.append(threading.get_ident())
                return original_walk(*args, **kwargs)

            with (
                mock.patch("os.walk", side_effect=track_walk) as walk,
                mock.patch.object(
                    Path, "read_bytes", autospec=True, return_value=b"config"
                ) as read,
            ):
                app.refresh_task_view()
                await pilot.pause()
            assert walk.call_count == 1
            assert ui_thread not in walk_threads
            assert read.call_count == 1, read.call_args_list

    asyncio.run(run())
