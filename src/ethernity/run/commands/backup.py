from __future__ import annotations

from pathlib import Path

import click

from ethernity.crypto import MNEMONIC_WORD_COUNTS
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.backup_facts import BackupFacts
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.output_checks import planned_backup_output
from ethernity.page_sizes import paper_size_display_name, paper_size_names
from ethernity.run import output
from ethernity.run.execution import command_errors, request_with_defaults
from ethernity.run.passphrase import passphrase_options, resolve_passphrase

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
    recovery_threshold: int | None,
    recovery_count: int | None,
    preview: bool,
    yes: bool,
    passphrase: str | None,
    passphrase_file: Path | None,
    passphrase_words: str | None,
    **options: object,
) -> None:
    """Create a backup."""

    with command_errors():
        request = request_with_defaults(
            ctx.obj,
            BackupRequest,
            recovery_method=_recovery_method(recovery_threshold, recovery_count),
            shard_threshold=recovery_threshold,
            shard_count=recovery_count,
            passphrase=resolve_passphrase(ctx, passphrase, passphrase_file),
            passphrase_words=int(passphrase_words) if passphrase_words is not None else None,
            **options,
        )
        if not _confirm_backup(request, preview=preview, yes=yes):
            return
        result = service.create_backup(request)
        details = _details(result.documents, result.doc_hash)

    output.print_result(
        "Backup documents created.",
        result.output_paths,
        (
            "Print every PDF at 100% (actual size).",
            "Scan the printed pages, then use Restore files to test recovery.",
            "Store shards separately from the encrypted backup documents.",
        ),
        details=details,
    )


def _recovery_method(threshold: int | None, count: int | None) -> str | None:
    """Return the method the flags ask for, or None to keep the saved recovery setup."""

    if count == 0:
        return "single_phrase"
    if threshold is None and count is None:
        return None
    return "custom_shards"


def _confirm_backup(request: BackupRequest, *, preview: bool, yes: bool) -> bool:
    issues, warnings = request.issues(), request.warnings()
    blocked = {issue.section for issue in issues}
    facts = request.facts()
    files = output.selected_paths_summary(
        input_paths=request.input_paths,
        input_dirs=request.input_dirs,
        base_dir=request.base_dir,
        empty_label="Choose at least one file or folder.",
    )
    recovery = "One recovery phrase"
    recommended = facts.recovery_method == "recommended_shards"
    if sheets := facts.recovery:
        recovery = f"{sheets.total} shards; any {sheets.required} can restore"
        if recommended:
            recovery += " (recommended)"
    setup = f"{paper_size_display_name(request.paper_size)}, {request.design.title()}"
    destination = display_path(planned_backup_output(request.output_dir))
    advanced = "optional"
    if blocked.intersection({"advanced", "recovery"}):
        advanced = "blocked"
    elif any(warning.section == "advanced" for warning in warnings):
        advanced = "warning"

    items = _documents(facts)
    items.append(("Print setup", setup))
    if request.qr_chunk_size is not None:
        items.append(("QR density", f"{request.qr_chunk_size} bytes"))
    return output.confirm(
        preview=preview,
        yes=yes,
        job="Backup",
        sections=(
            ("Files to back up", "missing" if "files" in blocked else "ready", files),
            ("Recovery method", "ready" if recommended else "warning", recovery),
            ("Print setup", "ready", setup),
            ("Save documents to", "blocked" if "output" in blocked else "ready", destination),
            ("Advanced", advanced, _advanced_summary(request, facts)),
        ),
        issues=issues,
        title="Documents to create",
        items=items,
        warnings=warnings,
    )


def _advanced_summary(request: BackupRequest, facts: BackupFacts) -> str:
    parts = []
    if request.base_dir is not None:
        parts.append(f"base folder {display_path(request.base_dir)}")
    if request.passphrase is not None:
        parts.append("custom passphrase")
    elif request.passphrase_words is not None:
        parts.append(f"{request.passphrase_words} generated words")
    if facts.signing_key_mode == "sharded":
        quorum = facts.signing_quorum
        parts.append(f"{quorum.total} key shards; any {quorum.required} can recover the key")
    else:
        parts.append("From settings" if facts.signing_key_mode is None else "Embedded in backup")
    if request.qr_chunk_size is not None:
        parts.append(f"QR {request.qr_chunk_size} bytes")
    return ", ".join(parts)


def _documents(facts: BackupFacts) -> list[tuple[str, str]]:
    items = [
        ("Backup pages", "Contain your encrypted files"),
        ("Recovery guide", "Instructions and a full text backup"),
    ]
    if sheets := facts.recovery:
        items.append(
            (format_count(sheets.total, "shard"), f"Any {sheets.required} unlock the backup")
        )
    else:
        items.append(("One recovery phrase", ""))
    if signing := facts.signing_recovery:
        items.append(
            (
                format_count(signing.total, "signing-key shard"),
                f"Any {signing.required} can recover the signing key",
            )
        )
    if facts.include_inventory:
        items.append(("Document inventory", "Lists the printed kit"))
    return items


def _details(
    documents: tuple[CreatedDocument, ...], doc_hash: bytes | None
) -> list[tuple[str, str]]:
    rows = [("Full fingerprint", doc_hash.hex())] if doc_hash is not None else []
    backup_pages = next((doc.pages for doc in documents if doc.kind == "backup"), None)
    counted = [doc.pages for doc in documents if doc.pages is not None]
    if backup_pages is not None and len(counted) == len(documents):
        rows.extend(
            (
                ("Backup pages", str(backup_pages)),
                ("Total printed pages", str(sum(counted))),
                ("PDF documents", str(len(documents))),
            )
        )
    return rows


__all__ = ["backup"]
