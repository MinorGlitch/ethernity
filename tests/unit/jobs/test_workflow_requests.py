"""Workflow entry points preserve canonical inputs through preparation and execution."""

from pathlib import Path
from unittest import mock

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.models import DocumentPlan, ShardingConfig, SigningSeedMode
from ethernity.jobs.backup import service as backup_service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.restore.service import RestoreRequest, restore
from ethernity.jobs.shared.events import Event, LoadedFiles, event_session
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.planning import plan_from_request
from tests.support.backups import PASSPHRASE, small_backup


@pytest.mark.parametrize(
    ("inputs", "code"),
    [
        ({"inputs": RecoveryInputs(passphrase="test phrase")}, "REPLACE_RECOVERY_SOURCE_REQUIRED"),
        (
            {"inputs": RecoveryInputs(payloads_file=Path("missing"))},
            "REPLACE_RECOVERY_UNLOCK_REQUIRED",
        ),
        ({"output_dir": None}, "REPLACE_RECOVERY_OUTPUT_REQUIRED"),
        ({"create_passphrase_recovery": False}, "REPLACE_RECOVERY_DOCUMENT_TYPE_REQUIRED"),
        (
            {"passphrase_replacement_count": 1},
            "REPLACE_RECOVERY_PASSPHRASE_REPLACEMENT_INPUT_REQUIRED",
        ),
        (
            {"signing_key_replacement_count": 1},
            "REPLACE_RECOVERY_SIGNING_KEY_REPLACEMENT_INPUT_REQUIRED",
        ),
    ],
)
def test_replacement_refuses_invalid_request_before_reading_input(
    tmp_path: Path, inputs, code: str
) -> None:
    fields = {
        "inputs": RecoveryInputs(payloads_file=tmp_path / "missing", passphrase="test phrase"),
        "output_dir": tmp_path / "new-shards",
    }
    request = ReplacementRecoveryRequest(**(fields | inputs))
    (issue,) = request.issues()
    assert issue.code == code
    with pytest.raises(JobValidationError) as failure:
        replace_recovery_docs(request)
    assert failure.value.code == code
    assert not (tmp_path / "new-shards").exists()


@pytest.mark.parametrize(
    ("inputs", "code"),
    [
        ({"inputs": RecoveryInputs(passphrase="test phrase")}, "RESTORE_SOURCE_REQUIRED"),
        ({"inputs": RecoveryInputs(payloads_file=Path("missing"))}, "RESTORE_UNLOCK_REQUIRED"),
        ({"output_path": None}, "RESTORE_OUTPUT_REQUIRED"),
        ({"target": "specific_update"}, "RESTORE_UPDATE_REQUIRED"),
        (
            {
                "inputs": RecoveryInputs(
                    payloads_file=Path("missing"),
                    passphrase="test phrase",
                    auth_text_file=Path("auth.txt"),
                    auth_payloads_file=Path("auth.bin"),
                )
            },
            "RESTORE_SIGNATURE_SOURCE_CONFLICT",
        ),
    ],
)
def test_restore_refuses_invalid_request_before_reading_input(
    tmp_path: Path, inputs, code: str
) -> None:
    fields = {
        "inputs": RecoveryInputs(payloads_file=tmp_path / "missing", passphrase="test phrase"),
        "output_path": tmp_path / "restored",
    }
    request = RestoreRequest(**(fields | inputs))
    with pytest.raises(JobValidationError) as failure:
        restore(request)
    assert failure.value.code == code
    assert not (tmp_path / "restored").exists()


def test_restore_revalidates_the_unsigned_policy_before_opening_a_source(tmp_path: Path) -> None:
    request = RestoreRequest(
        inputs=RecoveryInputs(payloads_file=tmp_path / "missing", passphrase="test phrase"),
        output_path=tmp_path / "new",
    )
    unchecked = request.model_copy(update={"allow_unsigned": "false"})
    with pytest.raises(ValueError, match="allow_unsigned"):
        restore(unchecked)
    assert not (tmp_path / "new").exists()


def test_restore_warns_before_allowing_unsigned_documents() -> None:
    request = RestoreRequest()
    assert not request.warnings()
    request.allow_unsigned = True
    (warning,) = request.warnings()
    assert warning.code == "RESTORE_UNSIGNED_ALLOWED"
    assert warning.severity == "warning"


def test_backup_execution_uses_the_files_and_quorums_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "sub" / "notes.txt"
    source.parent.mkdir()
    source.write_text("example")
    request = BackupRequest(
        config_path=DEFAULT_CONFIG_PATH,
        input_paths=[source],
        base_dir=tmp_path,
        output_dir=tmp_path / "output",
        recovery_method="custom_shards",
        shard_threshold=3,
        shard_count=5,
        signing_key_mode="sharded",
        signing_key_shard_threshold=2,
        signing_key_shard_count=4,
        passphrase_words=18,
    )
    generate = mock.Mock()
    monkeypatch.setattr(backup_service, "run_backup", generate)
    assert backup_service.create_backup(request) is generate.return_value

    options = generate.call_args.kwargs
    (item,) = options["input_files"]
    assert item.relative_path == "sub/notes.txt"
    assert item.data == b"example"
    assert options["output_dir"] == request.output_dir
    assert options["passphrase_words"] == 18
    assert options["render_origin"].kind == "root_backup"
    assert options["plan"] == DocumentPlan(
        sealed=False,
        sharding=ShardingConfig(3, 5),
        signing_seed_mode=SigningSeedMode.SHARDED,
        signing_seed_sharding=ShardingConfig(2, 4),
    )


def test_a_backup_request_is_settled_without_opening_a_file_it_names(tmp_path: Path) -> None:
    request = BackupRequest(
        config_path=DEFAULT_CONFIG_PATH,
        input_paths=[tmp_path / "not-there.txt"],
        qr_chunk_size=200,
        signing_key_mode="sharded",
    )

    config, plan = backup_service.settled_backup_request(request)

    assert config.qr_chunk_size == 200
    assert plan.sharding == plan.signing_seed_sharding == ShardingConfig(2, 3)


def test_backup_execution_refuses_an_empty_selection() -> None:
    with pytest.raises(JobValidationError) as failure:
        backup_service.create_backup(BackupRequest())
    assert failure.value.code == "BACKUP_FILES_REQUIRED"


def test_backup_checks_destination_before_reading_input(tmp_path: Path) -> None:
    file = tmp_path / "occupied"
    file.touch()
    request = BackupRequest(output_dir=file, input_paths=[tmp_path / "missing"])
    with pytest.raises(JobValidationError) as failure:
        backup_service.create_backup(request)
    assert failure.value.code == "BACKUP_DESTINATION_NOT_DIRECTORY"


def test_recovery_normalizes_fingerprints_without_changing_the_callers_request() -> None:
    request = RestoreRequest(
        inputs=RecoveryInputs(recovery_text=small_backup().original.text, passphrase=PASSPHRASE),
        extension_doc_hash="  " + "AB" * 32 + "  ",
        expected_head_doc_hash="CD" * 32,
    )
    plan = plan_from_request(
        request.inputs,
        extension_doc_hash=request.extension_doc_hash,
        expected_head_doc_hash=request.expected_head_doc_hash,
    )
    assert plan.extension_doc_hash == "ab" * 32
    assert plan.expected_head_doc_hash == "cd" * 32
    assert request.extension_doc_hash == "  " + "AB" * 32 + "  "
    assert request.expected_head_doc_hash == "CD" * 32


@pytest.mark.parametrize(
    "inputs",
    (
        {"extension_doc_hash": "short"},
        {"expected_head_doc_hash": "zz" * 32},
        {"extension_index": 1, "extension_doc_hash": "ab" * 32},
        {"extension_doc_hash": "AB" * 32, "expected_head_doc_hash": "invalid"},
    ),
)
def test_invalid_recovery_selection_fails_before_reading_any_pages(inputs) -> None:
    with pytest.raises(
        ValueError, match="32-byte lowercase hex value|use either --extension-index"
    ):
        plan_from_request(RecoveryInputs(source_paths=[Path("missing.pdf")]), **inputs)


def test_conflicting_authentication_sources_fail_before_reading_any_pages() -> None:
    inputs = RecoveryInputs(
        source_paths=[Path("missing.pdf")],
        auth_text_file=Path("auth.txt"),
        auth_payloads_file=Path("auth.bin"),
    )
    with pytest.raises(ValueError, match="use either --auth-fallback-file or --auth-payloads-file"):
        plan_from_request(inputs)


def test_a_backup_tells_the_name_and_the_size_of_each_file_it_has_loaded(tmp_path: Path) -> None:
    (tmp_path / "mail").mkdir()
    (tmp_path / "mail" / "long.txt").write_text("a long letter" * 100, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("example", encoding="utf-8")
    request = BackupRequest(
        config_path=DEFAULT_CONFIG_PATH,
        input_paths=[tmp_path / "notes.txt"],
        input_dirs=[tmp_path / "mail"],
        base_dir=tmp_path,
    )
    events: list[Event] = []

    with event_session(events.append):
        prepared = backup_service.prepare_backup_run(request)

    [last] = [event for event in events if isinstance(event, LoadedFiles)]
    loaded = {(item.relative_path, len(item.data)) for item in prepared.input_files}
    assert set(last.files) == loaded == {("mail/long.txt", 1300), ("notes.txt", 7)}
