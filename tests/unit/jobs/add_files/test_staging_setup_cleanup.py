"""Staging ownership begins before renderer setup can fail."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ethernity.config import AppConfig
from ethernity.core.execution_control import OperationCancelled
from ethernity.core.models import DocumentPlan
from ethernity.crypto.signing import derive_public_key
from ethernity.jobs.shared import backup, recovery_sheets
from ethernity.jobs.shared.file_inputs import InputFile
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from ethernity.qr.codec import QrConfig
from ethernity.render.types import DocumentOrigin


def _create_backup(parent: Path, config: AppConfig):
    return backup.run_backup(
        input_files=[InputFile(None, "sample.txt", b"sample", 0)],
        output_dir=parent,
        plan=DocumentPlan(sealed=False),
        passphrase="test passphrase",
        config=config,
        render_origin=DocumentOrigin(kind="root_backup"),
    )


@pytest.fixture
def backup_config(monkeypatch):
    monkeypatch.setattr(
        backup, "_encrypt_backup_inputs", lambda *_args: (b"ciphertext", "test passphrase")
    )
    return AppConfig(
        design_name="sentinel", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=1024
    )


@pytest.fixture(params=["backup", "replacement"])
def staged_workflow(request, tmp_path, monkeypatch, backup_config):
    parent = tmp_path / "outputs"
    parent.mkdir()
    (parent / "keep.txt").write_text("unrelated output")
    if request.param == "backup":
        module = backup

        def run():
            return _create_backup(parent, backup_config)
    else:
        module = recovery_sheets
        seed = b"s" * 32
        credentials = recovery_sheets.SheetCredentials(
            trust=RecoveryTrust(b"d" * 8, b"h" * 32, derive_public_key(seed)),
            passphrase="test passphrase",
            signing_seed=seed,
        )

        def run():
            return recovery_sheets.publish_shards(
                credentials.passphrase_shards(threshold=2, count=3),
                doc_id=credentials.trust.doc_id,
                config=backup_config,
                output_dir=parent / "replacement",
            )

    return SimpleNamespace(run=run, module=module, parent=parent)


def _assert_clean(workflow) -> None:
    assert list(workflow.parent.iterdir()) == [workflow.parent / "keep.txt"]
    assert (workflow.parent / "keep.txt").read_text() == "unrelated output"


def test_a_stop_during_renderer_setup_removes_staged_content(staged_workflow, monkeypatch) -> None:
    error = OperationCancelled()

    def fail_setup(*_args, **_kwargs):
        (stage,) = staged_workflow.parent.glob(".staging-*")
        (stage / "partial.pdf").write_bytes(b"partial document")
        raise error

    monkeypatch.setattr(staged_workflow.module, "RenderService", fail_setup)
    with pytest.raises(OperationCancelled) as caught:
        staged_workflow.run()
    assert caught.value is error
    _assert_clean(staged_workflow)


def test_backup_input_setup_failure_removes_staging(tmp_path, monkeypatch, backup_config) -> None:
    error = RuntimeError("recovery_inputs failed")
    monkeypatch.setattr(backup.RenderService, "recovery_inputs", Mock(side_effect=error))
    parent = tmp_path / "outputs"
    with pytest.raises(RuntimeError) as caught:
        _create_backup(parent, backup_config)
    assert caught.value is error
    assert list(parent.iterdir()) == []
