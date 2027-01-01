"""The Add Files job checks requests before opening their sources or publishing."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import add_files, prepare_review
from ethernity.jobs.shared.issues import JobValidationError
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import PASSPHRASE, small_backup


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"inputs": RecoveryInputs(passphrase="test phrase")}, "ADD_FILES_SOURCE_REQUIRED"),
        (
            {
                "inputs": RecoveryInputs(
                    source_paths=[Path("missing.pdf")],
                    passphrase="test phrase",
                    recovery_text="broken",
                )
            },
            "ADD_FILES_RECOVERY_TEXT_INVALID",
        ),
        (
            {
                "inputs": RecoveryInputs(
                    source_paths=[Path("missing.pdf")],
                    passphrase="test phrase",
                    auth_text_file=Path("auth.txt"),
                    auth_payloads_file=Path("auth.bin"),
                )
            },
            "ADD_FILES_SIGNATURE_SOURCE_CONFLICT",
        ),
        ({"input_paths": []}, "ADD_FILES_INPUT_REQUIRED"),
        (
            {"inputs": RecoveryInputs(source_paths=[Path("missing.pdf")])},
            "ADD_FILES_UNLOCK_REQUIRED",
        ),
        ({"allow_stale_head": False}, "ADD_FILES_HEAD_TRUST_REQUIRED"),
    ],
)
def test_invalid_request_never_opens_backup_or_creates_output(
    tmp_path: Path, changes, code: str
) -> None:
    fields = {
        "inputs": RecoveryInputs(source_paths=[tmp_path / "missing.pdf"], passphrase="test phrase"),
        "input_paths": [tmp_path / "missing.txt"],
        "output_dir": tmp_path / "update",
        "allow_stale_head": True,
    }
    request = AddFilesRequest(**(fields | changes))
    assert [issue.code for issue in request.issues()] == [code]

    with pytest.raises(JobValidationError) as failure:
        add_files(request)
    assert failure.value.code == code
    assert not (tmp_path / "update").exists()


@pytest.mark.slow
@pytest.mark.parametrize("change", ["input selection", "reviewed destination", "settings"])
def test_changed_review_stops_publication(tmp_path: Path, change: str) -> None:
    config = tmp_path / "settings.toml"
    config.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    selected = tmp_path / "new.txt"
    selected.write_bytes(b"new")
    request = AddFilesRequest(
        inputs=RecoveryInputs(recovery_text=small_backup().original.text, passphrase=PASSPHRASE),
        config_path=config,
        allow_stale_head=True,
        input_paths=[selected],
        output_dir=tmp_path / "reviewed",
    )
    assert not prepare_review(request)
    review = request.assessment
    assert review is not None and review.assessed is not None

    if change == "input selection":
        extra = tmp_path / "extra.txt"
        extra.write_bytes(b"more")
        request.input_paths.append(extra)
    elif change == "reviewed destination":
        review.assessed.prepared.request.output_dir = tmp_path / "changed"
    else:
        config.write_bytes(config.read_bytes() + b"\n# changed after review\n")

    with pytest.raises(JobValidationError) as failure:
        add_files(request)
    assert failure.value.code == "ADD_FILES_REVIEW_CHANGED"
    assert not (tmp_path / "reviewed").exists()
    assert not (tmp_path / "changed").exists()


def test_unchecked_sheet_count_is_rejected_before_missing_source() -> None:
    request = AddFilesRequest(create_recovery_sheets=True)
    unchecked = request.model_copy(update={"recovery_sheet_count": 256})

    with pytest.raises(ValueError, match="shard count must be between 1 and 255"):
        add_files(unchecked)


def test_failed_threshold_edit_cannot_bypass_quorum_check() -> None:
    request = AddFilesRequest(create_recovery_sheets=True)
    with pytest.raises(ValueError, match="recovery threshold cannot exceed shard count"):
        request.recovery_threshold = 4

    with pytest.raises(ValueError, match="recovery threshold cannot exceed shard count"):
        add_files(request)
