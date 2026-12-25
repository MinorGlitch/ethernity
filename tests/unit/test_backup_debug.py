"""Which parts of the backup diagnostics a screen may show."""

from __future__ import annotations

from pathlib import Path

from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_debug import blocks_without_secrets
from ethernity.tasks.models import TaskDiagnosticBlock, TaskDiagnostics

PASSPHRASE = "quincemarbleotter"
CONTENTS = "the house goes to Ada"


def _diagnostics(folder: Path) -> TaskDiagnostics:
    file = folder / "will.txt"
    file.write_text(CONTENTS, encoding="utf-8")
    return BackupTaskState(input_paths=[file], passphrase=PASSPHRASE).diagnostics()


def test_what_is_shown_has_no_passphrase_no_contents_and_no_private_key(tmp_path: Path) -> None:
    diagnostics = _diagnostics(tmp_path)
    shown = blocks_without_secrets(diagnostics)
    assert [block.title for block in shown] == [
        "Input entries",
        "Backup metadata (JSON)",
        "Backup metadata (CBOR)",
        "Signing Public Key (hex)",
    ]
    (private,) = (b for b in diagnostics.blocks if b.title == "Signing Private Key (hex)")
    assert private.sensitive_content is not None
    assert all(block.sensitive_content is None for block in shown)
    text = "\n".join(block.content for block in shown)
    for secret in (PASSPHRASE, CONTENTS, CONTENTS.encode().hex(), private.sensitive_content):
        assert secret not in text


def test_a_block_that_nobody_named_is_left_out(tmp_path: Path) -> None:
    diagnostics = _diagnostics(tmp_path)
    new = TaskDiagnosticBlock(title="Something new", content=PASSPHRASE)
    more = diagnostics.model_copy(update={"blocks": (new, *diagnostics.blocks)})
    assert blocks_without_secrets(more) == blocks_without_secrets(diagnostics)


def test_of_an_error_only_its_kind_is_told(tmp_path: Path) -> None:
    gone = BackupTaskState(input_paths=[tmp_path / "gone" / "will.txt"]).diagnostics()
    (block,) = blocks_without_secrets(gone)
    assert block.title == "The backup can't be prepared"
    assert block.content == "A file you marked is gone."
    odd = TaskDiagnostics(
        title="",
        blocks=(TaskDiagnosticBlock(title="Preparation Error", content=f"KeyError: {PASSPHRASE}"),),
    )
    (block,) = blocks_without_secrets(odd)
    assert block.content == "Preparing it failed. The error: KeyError"
