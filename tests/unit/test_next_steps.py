"""What `ethernity run` tells the user to do after new documents were saved.

Backup and restore are held by ``tests/integration/run_output_real.txt``, and Add files by
``tests/integration/test_add_files_review_execution.py``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ethernity.tasks import kit, rebuild, replace_recovery_docs
from ethernity.tasks.kit import PrintKitTaskState
from ethernity.tasks.rebuild import RebuildTaskState
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState


def test_a_printed_kit_names_the_print_size(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved = SimpleNamespace(
        output_path=tmp_path / "kit.pdf", html_path=None, chunk_count=2, bytes_total=9
    )
    monkeypatch.setattr(kit, "create_kit", lambda _request: saved)

    result = PrintKitTaskState(output_path=tmp_path / "kit.pdf").execute()

    assert result.next_steps == (
        "Print the PDF at 100% (actual size).",
        "Keep the latest backup fingerprint separately to check for missing updates.",
    )


@pytest.mark.parametrize(
    ("preserved", "words"),
    [
        (True, "The signing key is preserved."),
        (False, "A new signing key was created."),
        (None, "An embedded signing key is preserved."),
    ],
)
def test_a_rebuilt_backup_says_which_sheets_and_keys_belong_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, preserved: bool | None, words: str
) -> None:
    saved = SimpleNamespace(
        qr_path=tmp_path / "qr.pdf",
        recovery_path=tmp_path / "recovery.pdf",
        shard_paths=(),
        signing_key_shard_paths=(),
        kit_index_path=None,
        signing_key_preserved=preserved,
        doc_hash=b"D" * 32,
    )
    monkeypatch.setattr(rebuild, "execute_rebuild", lambda _request, **_options: saved)
    state = RebuildTaskState(
        source_paths=[tmp_path / "backup.pdf"],
        passphrase="secret",
        allow_stale_head=True,
        output_dir=tmp_path / "rebuilt",
    )

    assert state.execute().next_steps == (
        "Print every new PDF at 100% (actual size).",
        "Test recovery from scans of the new backup and recovery sheets before "
        "retiring the old documents.",
        "Keep the sheets with the matching backup version.",
        f"The rebuilt backup uses the same passphrase. {words}",
        "Use Create backup when you need a new passphrase or signing key.",
    )


def test_replaced_sheets_are_stored_before_the_old_ones_go(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved = SimpleNamespace(shard_paths=(), signing_key_shard_paths=())
    monkeypatch.setattr(
        replace_recovery_docs, "execute_replacement_recovery", lambda _request, **_options: saved
    )
    state = ReplaceRecoveryDocsTaskState(
        source_paths=[tmp_path / "backup.pdf"],
        passphrase="secret",
        allow_stale_head=True,
        output_dir=tmp_path / "sheets",
    )

    assert state.execute().next_steps == (
        "Print every replacement sheet at 100% (actual size).",
        "Test recovery with scans of the required number of matching replacement sheets.",
        "Store the new sheets before retiring the old set.",
    )
