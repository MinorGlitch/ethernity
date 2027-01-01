from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.jobs.shared.backup_facts import BackupResult


@pytest.mark.parametrize("with_sheets", (False, True), ids=("phrase", "all-sheets"))
def test_carriers_are_selected_by_role_without_guessing_filenames(
    with_sheets: bool, tmp_path: Path
) -> None:
    passphrase_sheets = (
        (tmp_path / "envelope-red.pdf", tmp_path / "envelope-blue.pdf", tmp_path / "third.pdf")
        if with_sheets
        else ()
    )
    signing_sheets = (
        (tmp_path / "key-holder-one.pdf", tmp_path / "key-holder-two.pdf") if with_sheets else ()
    )
    result = BackupResult(
        doc_id=b"D" * 8,
        qr_path=tmp_path / "user-chosen-name.pdf",
        recovery_path=tmp_path / "shard-looking-plaintext-guide.pdf",
        shard_paths=passphrase_sheets,
        signing_key_shard_paths=signing_sheets,
        kit_index_path=tmp_path / "main-looking-index.pdf",
    )
    assert result.output_paths == (
        result.qr_path,
        result.recovery_path,
        *passphrase_sheets,
        *signing_sheets,
        result.kit_index_path,
    )
    assert result.recovery_check_paths == (
        result.qr_path,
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
