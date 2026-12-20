from __future__ import annotations

from pathlib import Path

import click

from ethernity.crypto import MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.page_sizes import paper_size_names
from ethernity.run.execution import run_task
from ethernity.run.passphrase import passphrase_options, resolve_passphrase
from ethernity.run.task_state import saved_task_state
from ethernity.tasks.backup import BackupTaskState

PASSPHRASE_WORD_CHOICES = tuple(str(count) for count in MNEMONIC_WORD_COUNTS)


@click.command()
@click.option(
    "--input",
    "input_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="File or folder to include. Repeat for multiple paths.",
)
@click.option(
    "--input-dir",
    "input_dirs",
    multiple=True,
    type=click.Path(file_okay=False, exists=False, path_type=Path),
    help="Folder to include. Repeat for multiple folders.",
)
@click.option(
    "--base-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Base folder used for relative paths in the backup. Defaults to the saved setting.",
)
@click.option(
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Parent folder for backup-<id>. Defaults to the saved setting, then the current folder.",
)
@click.option(
    "--recovery-threshold",
    type=click.IntRange(min=1, max=MAX_SHARES),
    help="How many recovery documents will be needed. Defaults to the saved setting, then 2.",
)
@click.option(
    "--recovery-count",
    type=click.IntRange(min=0, max=MAX_SHARES),
    help=(
        "How many recovery documents to create. Defaults to the saved setting, then 3. "
        "Use 0 for passphrase-only recovery."
    ),
)
@click.option(
    "--signing-key-mode",
    type=click.Choice(["embedded", "sharded"]),
    help="How the backup signing key is stored. Defaults to the saved setting, then embedded.",
)
@click.option(
    "--signing-key-threshold",
    "signing_key_shard_threshold",
    type=click.IntRange(min=1, max=MAX_SHARES),
    help="How many signing-key recovery documents will be needed.",
)
@click.option(
    "--signing-key-count",
    "signing_key_shard_count",
    type=click.IntRange(min=1, max=MAX_SHARES),
    help="How many signing-key recovery documents to create.",
)
@click.option("--qr-chunk-size", type=click.IntRange(min=1), help="Payload bytes per QR chunk.")
@click.option(
    "--paper",
    "paper_size",
    type=click.Choice(paper_size_names()),
    help="Paper size. Defaults to the saved setting.",
)
@click.option("--design", help="Built-in render style. Defaults to the saved setting.")
@click.option("--preview", is_flag=True, help="Preview the task without writing files.")
@click.option("--yes", is_flag=True, help="Run without interactive confirmation.")
@passphrase_options("Use this passphrase. Omit both passphrase options to generate one.")
@click.option(
    "--passphrase-words",
    type=click.Choice(PASSPHRASE_WORD_CHOICES),
    help="Generated passphrase word count.",
)
@click.pass_context
def backup(
    ctx: click.Context,
    input_paths: tuple[Path, ...],
    input_dirs: tuple[Path, ...],
    base_dir: Path | None,
    output_dir: Path | None,
    recovery_threshold: int | None,
    recovery_count: int | None,
    signing_key_mode: str | None,
    signing_key_shard_threshold: int | None,
    signing_key_shard_count: int | None,
    qr_chunk_size: int | None,
    paper_size: str | None,
    design: str | None,
    preview: bool,
    yes: bool,
    passphrase: str | None,
    passphrase_file: Path | None,
    passphrase_words: str | None,
) -> None:
    """Create a backup."""

    state = saved_task_state(
        ctx,
        BackupTaskState,
        input_paths=list(input_paths),
        input_dirs=list(input_dirs),
        base_dir=base_dir,
        output_dir=output_dir,
        recovery_method=_recovery_method(recovery_threshold, recovery_count),
        shard_threshold=recovery_threshold,
        shard_count=recovery_count,
        passphrase=resolve_passphrase(ctx, passphrase, passphrase_file),
        passphrase_words=int(passphrase_words) if passphrase_words is not None else None,
        paper_size=paper_size,
        design=design,
        signing_key_mode=signing_key_mode,
        signing_key_shard_threshold=signing_key_shard_threshold,
        signing_key_shard_count=signing_key_shard_count,
        qr_chunk_size=qr_chunk_size,
    )
    run_task(
        state,
        not_ready_message="Backup is not ready.",
        preview=preview,
        yes=yes,
    )


def _recovery_method(threshold: int | None, count: int | None) -> str | None:
    """Return the method the flags ask for, or None to keep the saved recovery setup."""

    if count == 0:
        return "single_phrase"
    if threshold is None and count is None:
        return None
    return "custom_shards"


__all__ = ["backup"]
