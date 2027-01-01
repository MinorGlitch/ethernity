from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from pydantic import ValidationError

from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto.sharding import recover_passphrase
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import execution, service
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.execution import AssessedAddFilesRun
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.issues import JobIssue, JobValidationError
from tests.support.backups import PASSPHRASE, small_backup, write_codes
from tests.support.commands import run_command


@pytest.fixture
def command(addition, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    return [
        "add-files",
        "--payloads-file",
        addition.inputs.payloads_file,
        "--allow-stale-head",
        "--input",
        addition.input_paths[0],
        "--passphrase",
        PASSPHRASE,
    ]


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    return path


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
def update(tmp_path: Path, config: Path, addition: AddFilesRequest) -> AddFilesRequest:
    addition.config_path = config
    addition.output_dir = tmp_path / "published"
    addition.base_dir = None
    return addition


@pytest.fixture
def publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    published = mock.Mock(
        side_effect=lambda payload, **_kwargs: _fake_executed(payload, tmp_path / "published")
    )
    monkeypatch.setattr(service, "execute_assessed_add_files", published)
    return published


@pytest.mark.parametrize(
    "with_issues", [True, False], ids=["issues-with-payload", "missing-payload"]
)
def test_unready_assessment_never_publishes(update, assessed, publish, monkeypatch, with_issues):
    review = service.AddFilesAssessment(
        request=update.model_copy(),
        assessed=assessed if with_issues else None,
        issues=(JobIssue(code="SOURCE_INVALID", message="Invalid source"),) if with_issues else (),
    )
    monkeypatch.setattr(service, "assess_add_files", lambda _: review)
    with pytest.raises(JobValidationError) as refused:
        service.add_files(update)
    publish.assert_not_called()
    if with_issues:
        assert refused.value.code == "SOURCE_INVALID"
    else:
        assert refused.value.code == issue_codes.RUNTIME_ERROR
        assert "must pass assessment" in str(refused.value)


def test_task_uses_saved_add_files_defaults_without_hardcoded_overrides(update, config, tmp_path):
    text = config.read_text(encoding="utf-8")
    before, section = text.split("[defaults.add_files]", 1)
    changed = section.replace('base_dir = ""', f"base_dir = {json.dumps(str(tmp_path))}", 1)
    config.write_text(before + "[defaults.add_files]" + changed, encoding="utf-8")

    assert update.resolved_base_dir() == tmp_path
    assert update.paper_size is None
    assert update.design is None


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


def test_optional_sheets_use_the_authenticated_root_and_approved_quorum(
    update: AddFilesRequest,
    publish: mock.Mock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update.inputs.passphrase = None
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    update.inputs.recovery_payload_files = [
        write_codes(tmp_path / "sheets.txt", backup.sheets()[:2])
    ]
    update.create_recovery_sheets = True
    assert service.prepare_review(update) == ()
    reviewed = update.assessment.assessed
    folder = (
        tmp_path
        / "published-recovery-sheets"
        / f"replacement-recovery-{reviewed.encrypted.doc_id.hex()}"
    )
    paths = tuple(folder / f"shard-{index}.pdf" for index in range(1, 4))
    create = mock.Mock(return_value=(paths, ()))
    monkeypatch.setattr(service, "publish_shards", create)

    def edit_during_publication(payload: AssessedAddFilesRun) -> PublishedExtensionResult:
        # A progress callback can still reach both the input and the approved request.
        for request in (update, payload.prepared.request):
            request.recovery_sheet_count = 5
            request.recovery_threshold = 4
            request.output_dir = tmp_path / "changed"
        return _fake_executed(payload, tmp_path / "published")

    publish.side_effect = edit_during_publication
    result = service.add_files(update)

    publish.assert_called_once()
    create.assert_called_once()
    (shards,) = create.call_args.args
    source = reviewed.prepared.source
    assert create.call_args.kwargs["config"] is reviewed.output_settings.config
    assert create.call_args.kwargs["output_dir"] == folder
    assert create.call_args.kwargs["doc_id"] == source.trust.doc_id
    assert len(shards) == 3
    assert all(shard.threshold == 2 and shard.share_count == 3 for shard in shards)
    assert all(
        shard.doc_hash == source.trust.doc_hash and shard.sign_pub == source.trust.sign_pub
        for shard in shards
    )
    assert recover_passphrase(shards[:2]) == source.passphrase
    assert not result.partial
    assert result.recovery_sheets.status == "created"
    assert result.recovery_sheets.paths == paths
    assert len(result.output_paths) == 5
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf", *paths)


def test_recovery_sheet_failure_reports_the_published_update_without_inviting_retry(
    update: AddFilesRequest,
    publish: mock.Mock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update.create_recovery_sheets = True
    create = mock.Mock(side_effect=ValueError("printer backend failed"))
    monkeypatch.setattr(service, "publish_shards", create)

    result = service.add_files(update)

    publish.assert_called_once()
    assert result.partial
    assert result.recovery_sheets.status == "failed"
    assert result.recovery_sheets.error == "printer backend failed"
    assert result.doc_hash == publish.call_args.args[0].encrypted.doc_hash.hex()
    assert len(result.output_paths) == 2
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf",)


def test_existing_recovery_sheet_output_blocks_publication(
    update, assessed, publish, tmp_path, monkeypatch
):
    # Fix only the ciphertext, so the destination can be taken before assessment.
    monkeypatch.setattr(
        execution, "encrypt_prepared_extension_document", lambda _: assessed.encrypted
    )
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
    with pytest.raises(JobValidationError) as refused:
        service.add_files(update)
    assert refused.value.code == issue.code
    publish.assert_not_called()


def test_sheet_destination_taken_during_publication_is_preserved(
    update: AddFilesRequest,
    publish: mock.Mock,
    tmp_path: Path,
) -> None:
    update.create_recovery_sheets = True
    assert service.prepare_review(update) == ()
    assert update.assessment is not None
    folder = update.assessment.recovery_sheet_output_dir
    assert folder is not None

    def take_folder(payload: AssessedAddFilesRun) -> PublishedExtensionResult:
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text("another process")
        return _fake_executed(payload, tmp_path / "published")

    publish.side_effect = take_folder
    result = service.add_files(update)

    assert result.partial
    assert result.recovery_sheets.error and "already exists" in result.recovery_sheets.error
    assert list(folder.iterdir()) == [folder / "keep.txt"]
    assert (folder / "keep.txt").read_text() == "another process"


@pytest.mark.parametrize(
    "code,details,section",
    [
        (issue_codes.ADD_FILES_NO_CHANGES, {}, "files"),
        (issue_codes.RECOVERY_HEAD_UNTRUSTED, {}, "source"),
        (issue_codes.RECOVERY_HEAD_UNTRUSTED, {"extension_index": 2}, "source"),
        (
            issue_codes.RECOVERY_HEAD_UNTRUSTED,
            {"expected_head_doc_hash": "ab" * 32, "validated_head_doc_hash": "cd" * 32},
            "freshness",
        ),
        (
            issue_codes.RECOVERY_HEAD_UNTRUSTED,
            {"freshness_scope": "supplied_carriers_only"},
            "freshness",
        ),
    ],
    ids=("unchanged", "missing-ancestor", "fork", "pin-mismatch", "freshness-unknown"),
)
def test_failed_review_identifies_the_section_and_blocks_execution_without_replanning(
    update, publish, monkeypatch, code, details, section
):
    if "expected_head_doc_hash" in details:
        update.allow_stale_head = False
        update.expected_head_doc_hash = " " + "AB" * 32 + " "
        assert update.expected_head_doc_hash == details["expected_head_doc_hash"]
    error = AddFilesError(code=code, message="Cannot publish update", details=details)
    prepare = mock.Mock(side_effect=error)
    monkeypatch.setattr(service, "prepare_add_files_run", prepare)

    (issue,) = service.prepare_review(update)
    assert (issue.code, issue.message, issue.section) == (code, error.message, section)
    assert update.issues() == service.prepare_review(update) == (issue,)
    with pytest.raises(JobValidationError) as refused:
        service.add_files(update)
    assert refused.value.code == code
    prepare.assert_called_once()
    publish.assert_not_called()


def test_reviewed_task_executes_the_approved_update_despite_later_edits(
    update, publish, config, tmp_path, monkeypatch
):
    assess = mock.Mock(wraps=service.assess_add_files)
    monkeypatch.setattr(service, "assess_add_files", assess)
    reviewed_config = config.read_bytes()
    assert service.prepare_review(update, force=True) == ()
    assert update.issues() == ()
    approved = update.assessment.assessed
    assert approved is not None
    assert update.resolved_update_mode() == UpdateMode.INCREMENTAL
    reviewed_task = ReviewedTask.capture(update)

    update.input_paths = [tmp_path / "later.txt"]
    config.write_bytes(reviewed_config + b"\n# changed after review\n")
    result = reviewed_task.execute()

    assess.assert_called_once()
    publish.assert_called_once()
    assert publish.call_args.args[0] is approved
    assert result.doc_hash == publish.call_args.args[0].encrypted.doc_hash.hex()
    assert len(result.output_paths) == 2
    assert result.recovery_check_paths == (tmp_path / "published" / "qr.pdf",)
    assert reviewed_task.config == reviewed_config
    assert reviewed_task.state_snapshot.input_paths == [tmp_path / "source.txt"]


def test_automatic_destination_is_shared_by_review_and_plan_until_the_source_changes(
    update, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    destination = tmp_path / f"backup-{backup.original.signature.doc_id.hex()}-update-03"
    update.output_dir = None

    service.prepare_review(update)

    assert update.output_dir is None
    assert update.resolved_output_dir() == destination
    assert update.issues() == ()

    update.inputs.payloads_file = tmp_path / "different-backup.txt"
    assert update.resolved_output_dir() is None
    update.output_dir = tmp_path / "custom"
    assert update.resolved_output_dir() == tmp_path / "custom"


def test_run_preview_assesses_add_files_once(command, publish, monkeypatch) -> None:
    assess = mock.Mock(wraps=service.assess_add_files)
    monkeypatch.setattr(service, "assess_add_files", assess)
    preview = run_command(
        [*command, "--preview"],
        env={"COLUMNS": "180"},
    )
    assess.assert_called_once()
    publish.assert_not_called()
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    assert "Save update to" in preview.output
    assert f"{backup.original.signature.doc_id.hex()}-update-03" in preview.output
    assert "Recovery requires the original backup and updates 01 through 03." in preview.output


def test_run_add_files_blocks_execution_when_assessment_fails(tmp_path: Path) -> None:
    destination = tmp_path / "update"
    result = run_command(
        [
            "add-files",
            "--scan",
            tmp_path / "missing-backup",
            "--output-dir",
            destination,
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
    assert not destination.exists()


def test_run_add_files_refuses_a_settings_change_after_review(
    publish: mock.Mock,
    monkeypatch: pytest.MonkeyPatch,
    config: Path,
    command,
) -> None:
    save = service.add_files

    def change_settings_before_saving(request: AddFilesRequest):
        config.write_bytes(config.read_bytes() + b"\n# Changed after review\n")
        return save(request)

    monkeypatch.setattr(service, "add_files", change_settings_before_saving)
    result = run_command(
        ["--config", config, *command, "--yes"],
        expect=1,
    )

    publish.assert_not_called()
    assert "Review it again before saving." in result.output


def test_add_files_reports_a_saved_update_after_shard_creation_failed(
    command, publish: mock.Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        service, "publish_shards", mock.Mock(side_effect=ValueError("printer failed"))
    )

    result = run_command(
        [*command, "--output-dir", "update", "--new-recovery-sheets", "--yes"],
        env={"COLUMNS": "180"},
    )

    publish.assert_called_once()
    assert "Added files as backup update 03, but shards were not created." in result.output
    assert "Not created: printer failed" in result.output
    assert "The update is saved. Use Replace shards with its new fingerprint" in result.output
    assert "Do not repeat Add files." in result.output
    assert "New full fingerprint" in result.output
    assert publish.call_args.args[0].encrypted.doc_hash.hex() in result.output
    assert "New chunks" in result.output
    assert str(Path("published/qr.pdf")) in result.output
    assert "Recovery requires the original backup and updates 01 through 03." in result.output
