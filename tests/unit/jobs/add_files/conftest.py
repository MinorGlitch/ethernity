"""A reviewed update for preparation, publication and approval tests."""

from pathlib import Path

import pytest

from ethernity.crypto import age_runtime
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.execution import AssessedAddFilesRun, assess_prepared_add_files
from ethernity.jobs.add_files.prepare import prepare_add_files_run
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from tests.support.backups import PASSPHRASE, SETTINGS, encrypt_quickly, small_backup, write_codes


@pytest.fixture
def addition(tmp_path: Path, monkeypatch, remember_decryption) -> AddFilesRequest:
    """Add one file to a signed original with two updates, without publishing anything."""
    monkeypatch.setattr(age_runtime, "_encrypt_with_pyrage", encrypt_quickly)
    backup = small_backup(updates=2, mode=UpdateMode.INCREMENTAL)
    source = write_codes(tmp_path / "carrier.txt", backup.signed)
    file = tmp_path / "source.txt"
    file.write_bytes(b"updated")
    return AddFilesRequest(
        inputs=RecoveryInputs(payloads_file=source, passphrase=PASSPHRASE),
        allow_stale_head=True,
        config_path=SETTINGS,
        output_dir=tmp_path / "chosen-output",
        input_paths=[file],
        base_dir=tmp_path,
    )


@pytest.fixture
def assessed(addition: AddFilesRequest) -> AssessedAddFilesRun:
    return assess_prepared_add_files(prepare_add_files_run(addition))
