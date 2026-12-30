from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup, prepare_backup_run
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import replace_recovery_docs
from ethernity.jobs.shared.issues import TaskValidationError

INVALID_BOUNDS = ((0, 3), (-1, 3), (256, 256), (2, 0), (3, 2), (2, 256))


@pytest.mark.parametrize("threshold,count", [(1, 1), (1, 255), (2, 3), (255, 255)])
def test_replacement_accepts_valid_bounds(threshold: int, count: int) -> None:
    request = ReplacementRecoveryRequest(
        recovery_threshold=threshold,
        recovery_document_count=count,
        signing_key_recovery_threshold=threshold,
        signing_key_recovery_count=count,
    )
    assert not request.replacement_option_issues()


@pytest.mark.parametrize("signing", [False, True])
@pytest.mark.parametrize("threshold,count", INVALID_BOUNDS)
def test_replacement_rejects_invalid_bounds(signing: bool, threshold: int, count: int) -> None:
    with pytest.raises(ValueError, match="threshold|count"):
        if signing:
            ReplacementRecoveryRequest(
                signing_key_recovery_threshold=threshold, signing_key_recovery_count=count
            )
        else:
            ReplacementRecoveryRequest(recovery_threshold=threshold, recovery_document_count=count)


@pytest.mark.parametrize("threshold,count", [(None, 3), (2, None)])
def test_replacement_requires_both_values_when_either_is_supplied(threshold, count) -> None:
    with pytest.raises(ValueError, match="recovery_threshold|recovery_document_count"):
        ReplacementRecoveryRequest(recovery_threshold=threshold, recovery_document_count=count)
    signing = ReplacementRecoveryRequest(
        signing_key_recovery_threshold=threshold, signing_key_recovery_count=count
    )
    (issue,) = signing.replacement_option_issues()
    assert issue.code == "REPLACE_RECOVERY_SIGNING_KEY_QUORUM_REQUIRED"


def test_replacement_rechecks_a_quorum_after_a_refused_assignment(tmp_path: Path) -> None:
    request = ReplacementRecoveryRequest(
        payloads_file=tmp_path / "missing", passphrase="test phrase", output_dir=tmp_path / "new"
    )
    with pytest.raises(ValueError, match="count must be at least the threshold"):
        request.recovery_document_count = 1
    with pytest.raises(ValueError, match="count must be at least the threshold"):
        replace_recovery_docs(request)


def test_replacement_checks_fields_updated_without_validation(tmp_path: Path) -> None:
    request = ReplacementRecoveryRequest(
        payloads_file=tmp_path / "missing", passphrase="test phrase", output_dir=tmp_path / "new"
    )
    unchecked = request.model_copy(update={"recovery_document_count": 256})
    with pytest.raises(ValueError, match="count must be at most 255"):
        replace_recovery_docs(unchecked)


@pytest.mark.parametrize("threshold,count", [(1, 1), (1, 255), (2, 3), (255, 255)])
def test_backup_accepts_valid_bounds(threshold: int, count: int) -> None:
    request = BackupRequest(
        recovery_method="custom_shards",
        shard_threshold=threshold,
        shard_count=count,
        signing_key_mode="sharded",
        signing_key_shard_threshold=threshold,
        signing_key_shard_count=count,
    )
    assert not request.advanced_issues()


@pytest.mark.parametrize("signing", [False, True])
@pytest.mark.parametrize("threshold,count", INVALID_BOUNDS)
def test_backup_rejects_invalid_bounds(signing: bool, threshold: int, count: int) -> None:
    with pytest.raises(ValueError, match="threshold|count"):
        if signing:
            BackupRequest(
                signing_key_mode="sharded",
                signing_key_shard_threshold=threshold,
                signing_key_shard_count=count,
            )
        else:
            BackupRequest(
                recovery_method="custom_shards", shard_threshold=threshold, shard_count=count
            )


@pytest.mark.parametrize("threshold,count", [(None, 3), (2, None)])
def test_backup_recovery_quorum_rejects_missing_values(threshold, count) -> None:
    with pytest.raises(ValueError, match="shard_threshold|shard_count"):
        BackupRequest(recovery_method="custom_shards", shard_threshold=threshold, shard_count=count)


@pytest.mark.parametrize(
    "values,code",
    [
        ({"signing_key_shard_count": 3}, "BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE"),
        ({"signing_key_shard_threshold": 2}, "BACKUP_SIGNING_KEY_QUORUM_INCOMPLETE"),
        (
            {"signing_key_shard_threshold": 2, "signing_key_shard_count": 3},
            "BACKUP_SIGNING_KEY_QUORUM_MODE_REQUIRED",
        ),
        (
            {"signing_key_mode": "sharded", "recovery_method": "single_phrase"},
            "BACKUP_SIGNING_KEY_SHARDS_REQUIRE_RECOVERY_DOCS",
        ),
    ],
)
@pytest.mark.parametrize("prepare", [prepare_backup_run, create_backup])
def test_backup_refuses_invalid_signing_choices_before_loading_inputs(
    prepare, values, code
) -> None:
    request = BackupRequest(input_paths=[Path("missing")], **values)
    with pytest.raises(TaskValidationError) as failure:
        prepare(request)
    assert failure.value.code == code


def test_backup_rechecks_a_quorum_after_a_refused_assignment() -> None:
    request = BackupRequest(input_paths=[Path("missing")], recovery_method="custom_shards")
    with pytest.raises(ValueError, match="count must be at least the threshold"):
        request.shard_count = 1
    with pytest.raises(ValueError, match="count must be at least the threshold"):
        create_backup(request)


def test_backup_checks_fields_updated_without_validation() -> None:
    request = BackupRequest(input_paths=[Path("missing")], recovery_method="custom_shards")
    unchecked = request.model_copy(update={"shard_count": 256})
    with pytest.raises(ValueError, match="count must be at most 255"):
        create_backup(unchecked)


def test_replacement_signing_shards_default_to_the_recovery_quorum() -> None:
    request = ReplacementRecoveryRequest(
        create_passphrase_recovery=False,
        create_signing_key_recovery=True,
        recovery_threshold=3,
        recovery_document_count=5,
    )
    assert not request.replacement_option_issues()
    assert request.signing_key_recovery_quorum() == (3, 5)


def test_compatible_replacement_uses_existing_shard_quorum() -> None:
    request = ReplacementRecoveryRequest(
        recovery_documents=[Path("old-shard.pdf")],
        passphrase_replacement_count=1,
    )
    assert not request.replacement_option_issues()
