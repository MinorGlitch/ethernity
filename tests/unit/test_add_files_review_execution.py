from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from pydantic import ValidationError

from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import service
from ethernity.jobs.add_files.errors import AddFilesIssue
from ethernity.jobs.add_files.execution import AssessedAddFilesRun
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.issues import TaskValidationError
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from tests.support.commands import run_command


def _valid_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    return path


def _fake_assessed(marker: bytes = b"A") -> AssessedAddFilesRun:
    stats = SimpleNamespace(
        changed_file_count=2,
        file_bytes=12,
        new_chunks=1,
        reused_chunks=2,
    )
    prepared = SimpleNamespace(
        plan=SimpleNamespace(
            update_mode=UpdateMode.INCREMENTAL,
            parent=SimpleNamespace(head_index=2, head_doc_hash=b"P" * 32),
            signing_key=SimpleNamespace(trust=RecoveryTrust(b"R" * 8, b"H" * 32, b"K" * 32)),
        ),
        signing_seed=b"S" * 32,
        request=AddFilesRequest(),
        next_index=3,
        changed_paths=("changed.txt",),
        new_paths=("new.txt",),
        unchanged_paths=("same.txt",),
        encryption_passphrase="resolved-passphrase",
    )
    encrypted = SimpleNamespace(
        built=SimpleNamespace(stats=stats),
        plaintext_size=11,
        ciphertext=b"ciphertext-" + marker,
        doc_id=b"D" * 8,
        doc_hash=marker * 32,
    )
    output_settings = SimpleNamespace(
        config=SimpleNamespace(paper_size="A4", design_name="sentinel"),
        qr_chunk_size=512,
    )
    return AssessedAddFilesRun(
        prepared=prepared, encrypted=encrypted, output_settings=output_settings
    )


def _fake_executed(assessed: AssessedAddFilesRun, output_root: Path) -> PublishedExtensionResult:
    return PublishedExtensionResult(
        index=assessed.prepared.next_index,
        doc_id=assessed.encrypted.doc_id,
        doc_hash=assessed.encrypted.doc_hash,
        qr_document_path=output_root / "qr.pdf",
        recovery_document_path=output_root / "recovery.pdf",
        final_dir=output_root,
    )


@pytest.fixture
def update(tmp_path: Path) -> AddFilesRequest:
    return AddFilesRequest(
        config_path=_valid_config(tmp_path),
        source_paths=[tmp_path / "published"],
        output_dir=tmp_path / "published",
        allow_stale_head=True,
        input_paths=[tmp_path / "new.txt"],
        passphrase="secret",
    )


@pytest.fixture
def assessed(monkeypatch: pytest.MonkeyPatch) -> AssessedAddFilesRun:
    """Stop just before rendering so review and publication share a known payload."""

    payload = _fake_assessed()

    def prepare(request: AddFilesRequest):
        payload.prepared.request = request.model_copy(deep=True)
        return payload.prepared

    monkeypatch.setattr(service, "prepare_add_files_run", prepare)
    monkeypatch.setattr(service, "assess_prepared_add_files", lambda _prepared: payload)
    return payload


@pytest.fixture
def publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    published = mock.Mock(
        side_effect=lambda payload, **_kwargs: _fake_executed(payload, tmp_path / "published")
    )
    monkeypatch.setattr(service, "execute_assessed_add_files", published)
    return published


@pytest.mark.parametrize(
    ("has_issues", "has_payload"),
    [(True, False), (True, True), (False, False)],
)
def test_unready_assessment_never_publishes(
    update: AddFilesRequest,
    publish: mock.Mock,
    monkeypatch: pytest.MonkeyPatch,
    has_issues: bool,
    has_payload: bool,
) -> None:
    issues = (AddFilesIssue(code="SOURCE_INVALID", message="Invalid source"),) if has_issues else ()
    assessment = service.AddFilesAssessment(
        request=update.model_copy(),
        assessed=_fake_assessed() if has_payload else None,
        issues=issues,
    )
    monkeypatch.setattr(service, "assess_add_files", mock.Mock(return_value=assessment))

    with pytest.raises(TaskValidationError) as refused:
        service.add_files(update)

    publish.assert_not_called()
    if has_issues:
        assert refused.value.code == "SOURCE_INVALID"
    else:
        assert refused.value.code == issue_codes.RUNTIME_ERROR
        assert "must pass assessment" in str(refused.value)


def test_task_uses_saved_add_files_defaults_without_hardcoded_overrides(
    tmp_path: Path,
) -> None:
    config_path = _valid_config(tmp_path)
    config_text = config_path.read_text(encoding="utf-8")
    add_files_start = config_text.index("[defaults.add_files]")
    recover_start = config_text.index("[defaults.recover]")
    add_files = config_text[add_files_start:recover_start]
    add_files = add_files.replace('base_dir = ""', f"base_dir = {json.dumps(str(tmp_path))}", 1)
    config_path.write_text(
        config_text[:add_files_start] + add_files + config_text[recover_start:],
        encoding="utf-8",
    )

    state = AddFilesRequest(
        config_path=config_path,
        source_paths=[Path("published")],
        output_dir=Path("published"),
        allow_stale_head=True,
        input_paths=[Path("new.txt")],
        passphrase="secret",
    )
    assert state.resolved_base_dir() == tmp_path
    assert state.paper_size is None
    assert state.design is None


def test_add_files_rejects_an_independent_recovery_or_signing_policy() -> None:
    options = dict(
        unlock_policy="custom",
        recovery_document_count=3,
        recovery_document_threshold=2,
        signing_key_mode="embedded",
        signing_key_recovery_count=3,
        signing_key_recovery_threshold=2,
    )
    with pytest.raises(ValidationError) as refused:
        AddFilesRequest.model_validate(options)
    assert {(e["loc"], e["type"]) for e in refused.value.errors()} == {
        ((name,), "extra_forbidden") for name in options
    }


def test_optional_recovery_sheets_delegate_to_replacement_recovery(
    update: AddFilesRequest,
    assessed: AssessedAddFilesRun,
    publish: mock.Mock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update.passphrase = None
    update.recovery_documents = [tmp_path / "root-sheet.pdf"]
    update.create_recovery_sheets = True
    folder = (
        tmp_path
        / "published-recovery-sheets"
        / f"replacement-recovery-{assessed.encrypted.doc_id.hex()}"
    )
    paths = tuple(folder / f"shard-{index}.pdf" for index in range(1, 4))
    create = mock.Mock(return_value=SimpleNamespace(shard_paths=paths, signing_key_shard_paths=()))
    monkeypatch.setattr(service, "create_replacement_documents", create)

    def edit_during_publication(payload: AssessedAddFilesRun) -> PublishedExtensionResult:
        # A progress callback can still reach both the input and the approved request.
        for request in (update, payload.prepared.request):
            request.recovery_sheet_count = 5
            request.recovery_threshold = 4
            request.output_dir = tmp_path / "changed"
        return _fake_executed(payload, tmp_path / "published")

    publish.side_effect = edit_during_publication
    service.prepare_review(update, force=True)
    result = service.add_files(update)

    publish.assert_called_once()
    create.assert_called_once()
    (material,) = create.call_args.args
    assert create.call_args.kwargs["config"] is assessed.output_settings.config
    assert material.trust is assessed.prepared.plan.signing_key.trust
    assert material.passphrase == assessed.prepared.encryption_passphrase
    assert material.signing_seed == assessed.prepared.signing_seed
    assert material.selected_extension_index == assessed.prepared.next_index
    assert material.selected_extension_doc_hash == assessed.encrypted.doc_hash.hex()
    request: ReplacementRecoveryRequest = create.call_args.kwargs["args"]
    assert request.source_paths == []
    assert request.parsed_recovery_text().require_frames() == ()
    assert request.recovery_threshold == 2
    assert request.recovery_document_count == 3
    assert request.create_passphrase_recovery
    assert not request.create_signing_key_recovery
    assert request.output_dir == folder
    assert not result.partial
    assert result.recovery_sheets.status == "created"
    assert result.recovery_sheets.paths == paths
    assert len(result.output_paths) == 5
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf", *paths)


def test_recovery_sheet_failure_reports_the_published_update_without_inviting_retry(
    update: AddFilesRequest,
    assessed: AssessedAddFilesRun,
    publish: mock.Mock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update.create_recovery_sheets = True
    create = mock.Mock(side_effect=ValueError("printer backend failed"))
    monkeypatch.setattr(service, "create_replacement_documents", create)

    result = service.add_files(update)

    publish.assert_called_once()
    assert result.partial
    assert result.recovery_sheets.status == "failed"
    assert result.recovery_sheets.error == "printer backend failed"
    assert result.doc_hash == assessed.encrypted.doc_hash.hex()
    assert len(result.output_paths) == 2
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf",)


def test_existing_recovery_sheet_output_blocks_publication(
    update: AddFilesRequest,
    assessed: AssessedAddFilesRun,
    publish: mock.Mock,
    tmp_path: Path,
) -> None:
    update.create_recovery_sheets = True
    folder = (
        tmp_path
        / "published-recovery-sheets"
        / f"replacement-recovery-{assessed.encrypted.doc_id.hex()}"
    )
    folder.mkdir(parents=True)
    service.prepare_review(update, force=True)

    (issue,) = update.issues()
    assert issue.code == "ADD_FILES_RECOVERY_OUTPUT_EXISTS"
    assert issue.section == "advanced"
    with pytest.raises(TaskValidationError) as refused:
        service.add_files(update)
    assert refused.value.code == issue.code
    publish.assert_not_called()


def test_review_assessment_is_shared_and_exact_payload_is_executed(
    update: AddFilesRequest, publish: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assessed = _fake_assessed()
    review = service.AddFilesAssessment(request=update.model_copy(), assessed=assessed)
    assess = mock.Mock(return_value=review)
    monkeypatch.setattr(service, "assess_add_files", assess)
    service.prepare_review(update, force=True)

    assert update.issues() == ()
    assert update.assessment is review
    assert update.resolved_update_mode() == UpdateMode.INCREMENTAL
    result = service.add_files(update)

    assess.assert_called_once()
    publish.assert_called_once()
    assert publish.call_args.args[0] is assessed
    assert result.doc_hash == (b"A" * 32).hex()
    assert len(result.output_paths) == 2
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf",)


def test_failed_assessment_blocks_review_without_replanning(
    update: AddFilesRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = AddFilesIssue(code=issue_codes.ADD_FILES_NO_CHANGES, message="nothing to publish")
    review = service.AddFilesAssessment(request=update.model_copy(), issues=(refusal,))
    assess = mock.Mock(return_value=review)
    monkeypatch.setattr(service, "assess_add_files", assess)

    service.prepare_review(update, force=True)
    (issue,) = update.issues()
    service.prepare_review(update)

    assert issue.code == issue_codes.ADD_FILES_NO_CHANGES
    assert issue.section == "files"
    assess.assert_called_once()


@pytest.mark.parametrize(
    ("message", "details", "expected_section"),
    (
        ("Missing ancestor document.", {}, "source"),
        ("Conflicting authenticated histories.", {"extension_index": 2}, "source"),
        (
            "Expected head does not match.",
            {"expected_head_doc_hash": "ab" * 32, "validated_head_doc_hash": "cd" * 32},
            "freshness",
        ),
        (
            "Newest loaded version must be acknowledged.",
            {"freshness_scope": "supplied_carriers_only"},
            "freshness",
        ),
    ),
    ids=("missing-ancestor", "fork", "pin-mismatch", "freshness-unknown"),
)
def test_add_files_review_routes_invalid_documents_and_head_trust_separately(
    update: AddFilesRequest,
    message: str,
    details: dict[str, object],
    expected_section: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update.allow_stale_head = False
    update.expected_head_doc_hash = "ab" * 32
    failure = AddFilesIssue(
        code=issue_codes.RECOVERY_HEAD_UNTRUSTED, message=message, details=details
    )
    review = service.AddFilesAssessment(request=update.model_copy(), issues=(failure,))
    monkeypatch.setattr(service, "assess_add_files", mock.Mock(return_value=review))

    service.prepare_review(update, force=True)

    (issue,) = update.issues()
    assert issue.section == expected_section
    assert issue.message == message


def test_reviewed_task_reuses_assessment_and_ignores_later_mutation(
    update: AddFilesRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assessed = _fake_assessed(b"R")
    review = service.AddFilesAssessment(request=update.model_copy(), assessed=assessed)
    assess = mock.Mock(return_value=review)
    monkeypatch.setattr(service, "assess_add_files", assess)
    config_path = update.config_path
    assert config_path is not None
    reviewed_config = config_path.read_bytes()

    def publish(payload):
        assert payload is assessed
        return _fake_executed(payload, tmp_path / "published")

    monkeypatch.setattr(service, "execute_assessed_add_files", publish)
    service.prepare_review(update, force=True)
    reviewed_task = ReviewedTask.capture(update)

    update.input_paths = [tmp_path / "later.txt"]
    config_path.write_bytes(reviewed_config + b"\n# changed after review\n")
    result = reviewed_task.execute()

    assess.assert_called_once()
    assert result.doc_hash == (b"R" * 32).hex()
    assert reviewed_task.config == reviewed_config
    assert reviewed_task.state_snapshot.input_paths == [tmp_path / "new.txt"]


def test_automatic_destination_is_shared_by_review_and_plan_until_the_source_changes(
    update: AddFilesRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "backup-2222222222222222-update-03"
    update.output_dir = None
    review = service.AddFilesAssessment(
        request=update.model_copy(update={"output_dir": destination}), assessed=_fake_assessed()
    )
    monkeypatch.setattr(service, "assess_add_files", mock.Mock(return_value=review))

    service.prepare_review(update)

    assert update.output_dir is None
    assert update.resolved_output_dir() == destination
    assert update.issues() == ()

    update.source_paths = [tmp_path / "different-backup.pdf"]
    assert update.resolved_output_dir() is None
    update.output_dir = tmp_path / "custom"
    assert update.resolved_output_dir() == tmp_path / "custom"


def test_run_preview_assesses_add_files_once(
    publish: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    review = service.AddFilesAssessment(
        request=AddFilesRequest(output_dir=Path("automatic-update")), assessed=_fake_assessed()
    )
    assess = mock.Mock(return_value=review)
    monkeypatch.setattr(service, "assess_add_files", assess)
    preview = run_command(
        [
            "add-files",
            "--scan",
            "published",
            "--allow-stale-head",
            "--input",
            "new.txt",
            "--passphrase",
            "secret",
            "--preview",
        ],
        env={"COLUMNS": "180"},
    )
    assess.assert_called_once()
    publish.assert_not_called()
    assert "automatic-update" in preview.output
    assert "Recovery requires the original backup and updates 01 through 03." in preview.output


def test_run_add_files_blocks_execution_when_assessment_fails(tmp_path: Path) -> None:
    result = run_command(
        [
            "add-files",
            "--scan",
            tmp_path / "missing-backup",
            "--output-dir",
            "update",
            "--allow-stale-head",
            "--input",
            tmp_path / "missing-input",
            "--passphrase",
            "secret",
            "--yes",
        ],
        expect=1,
    )

    assert "Add Files is not ready" in result.output
    assert not (tmp_path / "update").exists()


def test_run_add_files_refuses_a_settings_change_after_review(
    assessed: AssessedAddFilesRun,
    publish: mock.Mock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    config = _valid_config(tmp_path)
    save = service.add_files

    def change_settings_before_saving(request: AddFilesRequest):
        config.write_bytes(config.read_bytes() + b"\n# Changed after review\n")
        return save(request)

    monkeypatch.setattr(service, "add_files", change_settings_before_saving)
    result = run_command(
        [
            "--config",
            config,
            "add-files",
            "--scan",
            "published",
            "--allow-stale-head",
            "--input",
            "new.txt",
            "--passphrase",
            "secret",
            "--yes",
        ],
        expect=1,
    )

    publish.assert_not_called()
    assert "Review it again before saving." in result.output


def test_add_files_reports_a_saved_update_after_shard_creation_failed(
    assessed: AssessedAddFilesRun, publish: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        service, "create_replacement_documents", mock.Mock(side_effect=ValueError("printer failed"))
    )

    result = run_command(
        [
            "add-files",
            "--scan",
            "published",
            "--output-dir",
            "update",
            "--allow-stale-head",
            "--input",
            "new.txt",
            "--passphrase",
            "secret",
            "--new-recovery-sheets",
            "--yes",
        ],
        env={"COLUMNS": "180"},
    )

    publish.assert_called_once()
    assert "Added files as backup update 03, but shards were not created." in result.output
    assert "Not created: printer failed" in result.output
    assert "The update is saved. Use Replace shards with its new fingerprint" in result.output
    assert "Do not repeat Add files." in result.output
    assert "New full fingerprint" in result.output
    assert assessed.encrypted.doc_hash.hex() in result.output
    assert "New chunks" in result.output
    assert str(Path("published/qr.pdf")) in result.output
    assert "Recovery requires the original backup and updates 01 through 03." in result.output
