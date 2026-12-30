from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest

from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import BackupResult


@pytest.mark.parametrize("task", ("backup", "rebuild"))
@pytest.mark.parametrize("with_sheets", (False, True), ids=("phrase", "all-sheets"))
@pytest.mark.parametrize("doc_hash", (None, b"D" * 32), ids=("legacy", "known-identity"))
def test_backup_producers_mark_carriers_by_role_without_guessing_filenames(
    task: Literal["backup", "rebuild"],
    with_sheets: bool,
    doc_hash: bytes | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passphrase_sheets = (
        (tmp_path / "envelope-red.pdf", tmp_path / "envelope-blue.pdf", tmp_path / "third.pdf")
        if with_sheets
        else ()
    )
    signing_sheets = (
        (tmp_path / "key-holder-one.pdf", tmp_path / "key-holder-two.pdf") if with_sheets else ()
    )
    execution = BackupResult(
        doc_id=b"D" * 8,
        signing_key_preserved=True if task == "rebuild" else None,
        qr_path=tmp_path / "user-chosen-name.pdf",
        recovery_path=tmp_path / "shard-looking-plaintext-guide.pdf",
        shard_paths=passphrase_sheets,
        signing_key_shard_paths=signing_sheets,
        kit_index_path=tmp_path / "main-looking-index.pdf",
        doc_hash=doc_hash,
    )
    if task == "backup":
        source = tmp_path / "source.txt"
        source.write_text("test")
        request = BackupRequest(
            input_paths=[source],
            output_dir=tmp_path / "output",
            recovery_method="recommended_shards" if with_sheets else "single_phrase",
            signing_key_mode="sharded" if with_sheets else "embedded",
            signing_key_shard_threshold=2 if with_sheets else None,
            signing_key_shard_count=2 if with_sheets else None,
        )
        monkeypatch.setattr(service, "run_backup", lambda **options: execution)
        result = service.create_backup(request)
        assert result.doc_hash == doc_hash
    else:
        result = execution
        assert result.doc_hash == doc_hash

    assert result.output_paths == (
        execution.qr_path,
        execution.recovery_path,
        *passphrase_sheets,
        *signing_sheets,
        execution.kit_index_path,
    )
    assert result.recovery_check_paths == (
        execution.qr_path,
        *passphrase_sheets,
        *signing_sheets,
    )


def test_the_documents_of_a_backup_are_read_once(tmp_path: Path) -> None:
    result = BackupResult(
        doc_id=b"D" * 8,
        qr_path=tmp_path / "main.pdf",
        recovery_path=tmp_path / "guide.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
    )
    result.qr_path.touch()
    (document,) = result.documents
    result.qr_path.unlink()
    assert result.documents == (document,)
    assert document.kind == "backup" and document.pages is None
