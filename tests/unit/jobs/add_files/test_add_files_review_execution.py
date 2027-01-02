from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from pydantic import ValidationError
from rich.console import Console

from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.crypto.sharding import decode_shard_payload, recover_passphrase
from ethernity.encoding.chunking import reassemble_payload
from ethernity.encoding.frame_sets import split_main_and_auth_frames
from ethernity.encoding.framing import FrameType
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import execution, service
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared import events, issue_codes
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.frame_inputs import recovery_frames_from_scan
from ethernity.jobs.shared.recovery.inputs import load_shard_frames
from ethernity.run import output
from tests.support.backups import PASSPHRASE, small_backup, write_codes
from tests.support.commands import run_command


@pytest.fixture
def command(addition, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    # Rich can already have captured the runner's width before Click sets its environment.
    monkeypatch.setattr(
        output, "console", Console(width=180, force_terminal=False, legacy_windows=False)
    )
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


@pytest.fixture
def update(tmp_path: Path, config: Path, addition: AddFilesRequest) -> AddFilesRequest:
    addition.config_path = config
    addition.output_dir = tmp_path / "published"
    addition.base_dir = None
    return addition


def test_missing_assessment_payload_never_publishes(update):
    review = service.AddFilesAssessment(request=update.model_copy())
    update.store_review(update.assessment_key(), review)
    with pytest.raises(JobValidationError) as refused:
        service.add_files(update)
    assert refused.value.code == issue_codes.RUNTIME_ERROR
    assert "must pass assessment" in str(refused.value)
    assert not update.output_dir.exists()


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


@pytest.mark.slow
def test_optional_sheets_use_the_authenticated_root_and_approved_quorum(
    update, tmp_path: Path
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

    def edit_during_publication(event: events.Event) -> None:
        if event is events.Phase.PUBLISH:
            for request in (update, reviewed.prepared.request):
                request.recovery_sheet_count = 5
                request.recovery_threshold = 4
                request.output_dir = tmp_path / "changed"

    with events.event_session(edit_during_publication):
        result = service.add_files(update)

    assert update.output_dir == tmp_path / "changed"
    assert not update.output_dir.exists()
    assert result.executed.final_dir == tmp_path / "published"
    assert not result.partial
    assert result.recovery_sheets.status == "created"
    update_id = reviewed.encrypted.doc_id.hex()
    root_id = backup.original.signature.doc_id.hex()
    qr = tmp_path / "published" / f"qr_document-03-{update_id}.pdf"
    guide = tmp_path / "published" / f"recovery_document-03-{update_id}.pdf"
    paths = tuple(folder / f"shard-{root_id}-{number}-of-3.pdf" for number in (1, 2, 3))
    assert result.recovery_sheets.paths == paths
    assert result.output_paths == (qr, guide, *paths)
    assert result.recovery_check_paths == (qr, *paths)
    assert set(qr.parent.iterdir()) == {qr, guide}
    assert set(folder.iterdir()) == set(paths)
    frames = load_shard_frames([], paths)
    assert all(frame.doc_id == backup.original.signature.doc_id for frame in frames)
    shards = [decode_shard_payload(frame.data) for frame in frames]
    assert len(shards) == 3
    assert all(shard.threshold == 2 and shard.share_count == 3 for shard in shards)
    assert all(
        shard.doc_hash == backup.original.doc_hash and shard.sign_pub == backup.original.signer
        for shard in shards
    )
    assert recover_passphrase(shards[:2]) == PASSPHRASE


def test_existing_recovery_sheet_output_blocks_publication(update, assessed, tmp_path, monkeypatch):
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
    assert not update.output_dir.exists()
    update.create_recovery_sheets = False
    assert service.prepare_review(update) == ()
    assert update.assessment.ready


@pytest.mark.slow
def test_sheet_destination_taken_during_publication_is_preserved(update) -> None:
    update.create_recovery_sheets = True
    assert service.prepare_review(update) == ()
    folder = update.assessment.recovery_sheet_output_dir
    approved = update.assessment.assessed.encrypted.doc_hash
    assert folder is not None

    def take_folder(event: events.Event) -> None:
        if event is events.Phase.PUBLISH:
            folder.mkdir(parents=True)
            (folder / "keep.txt").write_text("another process")

    with events.event_session(take_folder):
        result = service.add_files(update)

    assert result.partial
    assert result.recovery_sheets.status == "failed"
    assert result.recovery_sheets.error and "already exists" in result.recovery_sheets.error
    assert result.doc_hash == approved.hex()
    assert len(result.output_paths) == 2 and all(path.is_file() for path in result.output_paths)
    assert result.recovery_check_paths == (result.executed.qr_document_path,)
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
    update, code, details, section
):
    if "expected_head_doc_hash" in details:
        update.allow_stale_head = False
        update.expected_head_doc_hash = " " + "AB" * 32 + " "
        assert update.expected_head_doc_hash == details["expected_head_doc_hash"]
    error = AddFilesError(code=code, message="Cannot publish update", details=details)
    with mock.patch.object(service, "prepare_add_files_run", side_effect=error):
        (issue,) = service.prepare_review(update)
    assert (issue.code, issue.message, issue.section) == (code, error.message, section)
    assert update.issues() == service.prepare_review(update) == (issue,)
    with pytest.raises(JobValidationError) as refused:
        service.add_files(update)
    assert refused.value.code == code
    assert not update.output_dir.exists()


@pytest.mark.slow
def test_reviewed_task_executes_the_approved_update_despite_later_edits(update, config, tmp_path):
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

    assert isinstance(result, service.AddFilesExecutionResult)
    assert result.doc_hash == approved.encrypted.doc_hash.hex()
    assert len(result.output_paths) == 2 and all(path.is_file() for path in result.output_paths)
    assert result.recovery_check_paths == (result.executed.qr_document_path,)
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


def test_preview_shows_the_automatic_update_folder_without_creating_it(command, tmp_path) -> None:
    preview = run_command([*command, "--preview"])
    assert not list(tmp_path.glob("backup-*-update-*"))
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
    tmp_path: Path,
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

    assert not list(tmp_path.glob("backup-*-update-*"))
    assert "Review it again before saving." in result.output


@pytest.mark.slow
def test_add_files_reports_a_saved_update_after_shard_creation_failed(
    command, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        service, "publish_shards", mock.Mock(side_effect=ValueError("printer failed"))
    )

    result = run_command(
        [*command, "--output-dir", "update", "--new-recovery-sheets", "--yes"],
    )

    (saved,) = (tmp_path / "update").glob("qr_document-03-*.pdf")
    frames = recovery_frames_from_scan([str(saved)]).frames
    pages, _ = split_main_and_auth_frames(list(frames))
    ciphertext = reassemble_payload(pages, expected_frame_type=FrameType.MAIN_DOCUMENT)
    _, fingerprint = doc_id_and_hash_from_ciphertext(ciphertext)
    assert "Added files as backup update 03, but shards were not created." in result.output
    assert "Not created: printer failed" in result.output
    assert "The update is saved. Use Replace shards with its new fingerprint" in result.output
    assert "Do not repeat Add files." in result.output
    assert "New full fingerprint" in result.output
    assert fingerprint.hex() in result.output
    assert "New chunks" in result.output
    assert saved.name in result.output
    assert "Recovery requires the original backup and updates 01 through 03." in result.output
