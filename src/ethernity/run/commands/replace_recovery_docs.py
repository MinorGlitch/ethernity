from __future__ import annotations

from pathlib import Path

import click

from ethernity.crypto.sharding import MAX_SHARES
from ethernity.jobs.replace import service
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.page_sizes import paper_size_names
from ethernity.run import output
from ethernity.run.commands.recovery_inputs import source_summary, unlock_input_summary
from ethernity.run.execution import command_errors, request_with_defaults
from ethernity.run.passphrase import passphrase_options, resolve_passphrase


@click.command("replace-recovery-docs")
@click.option(
    "--scan",
    "source_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Printed/scanned backup source. Repeat for multiple paths.",
)
@click.option(
    "--recovery-text",
    "recovery_text_file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Recovery text file for the existing backup.",
)
@click.option(
    "--payloads-file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing existing backup QR payloads.",
)
@passphrase_options("Passphrase to unlock the backup.")
@click.option(
    "--recovery-document",
    "recovery_documents",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Existing recovery document path. Repeat for multiple documents.",
)
@click.option(
    "--recovery-payloads-file",
    "recovery_payload_files",
    multiple=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing existing recovery document payloads. Repeat for multiple files.",
)
@click.option(
    "--signing-key-payloads-file",
    "signing_key_recovery_payload_files",
    multiple=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing signing-key recovery payloads. Repeat for multiple files.",
)
@click.option(
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Where replacement recovery documents will be saved.",
)
@click.option(
    "--expected-head",
    "expected_head_doc_hash",
    help="Expected latest backup fingerprint.",
)
@click.option("--allow-stale-head", is_flag=True, help="Accept scan source freshness risk.")
@click.option(
    "--recovery-threshold",
    type=click.IntRange(min=1, max=MAX_SHARES),
    default=2,
    show_default=True,
    help="How many replacement recovery documents will be needed.",
)
@click.option(
    "--recovery-count",
    "recovery_document_count",
    type=click.IntRange(min=1, max=MAX_SHARES),
    default=3,
    show_default=True,
    help="How many replacement recovery documents to create.",
)
@click.option(
    "--passphrase-recovery/--no-passphrase-recovery",
    "create_passphrase_recovery",
    default=True,
    help="Create replacement passphrase recovery documents.",
)
@click.option(
    "--signing-key-recovery",
    "create_signing_key_recovery",
    is_flag=True,
    help="Create replacement signing-key recovery documents.",
)
@click.option(
    "--signing-key-threshold",
    "signing_key_recovery_threshold",
    type=click.IntRange(min=1, max=MAX_SHARES),
    help="How many signing-key recovery documents will be needed.",
)
@click.option(
    "--signing-key-count",
    "signing_key_recovery_count",
    type=click.IntRange(min=1, max=MAX_SHARES),
    help="How many signing-key recovery documents to create.",
)
@click.option(
    "--passphrase-replacement-count",
    type=click.IntRange(min=1),
    help="How many passphrase recovery documents to replace.",
)
@click.option(
    "--signing-key-replacement-count",
    type=click.IntRange(min=1),
    help="How many signing-key recovery documents to replace.",
)
@click.option(
    "--paper",
    "paper_size",
    type=click.Choice(paper_size_names()),
    help="Paper size. Defaults to the saved setting.",
)
@click.option("--design", help="Built-in render style. Defaults to the saved setting.")
@click.option("--preview", is_flag=True, help="Preview the task without writing files.")
@click.option("--yes", is_flag=True, help="Run without interactive confirmation.")
@click.pass_context
def replace_recovery_docs(
    ctx: click.Context,
    passphrase: str | None,
    passphrase_file: Path | None,
    preview: bool,
    yes: bool,
    **options: object,
) -> None:
    """Create replacement recovery documents for an existing backup."""

    with command_errors():
        request = request_with_defaults(
            ctx.obj,
            ReplacementRecoveryRequest,
            passphrase=resolve_passphrase(ctx, passphrase, passphrase_file),
            **options,
        )
        if not _confirm_replace_recovery_docs(request, preview=preview, yes=yes):
            return
        result = service.replace_recovery_docs(request)
    output.print_result(
        "Replacement shards created.",
        result.output_paths,
        (
            "Print every replacement shard at 100% (actual size).",
            "Test recovery with scans of the required number of matching replacement shards.",
            "Store the new shards before retiring the old set.",
        ),
    )


def _confirm_replace_recovery_docs(
    request: ReplacementRecoveryRequest, *, preview: bool, yes: bool
) -> bool:
    issues, warnings = request.issues(), request.warnings()
    errors = {issue.code for issue in issues if issue.severity == "error"}
    selection = request.source_selection()
    if selection is None:
        source = "Choose backup documents."
    elif selection.source_kind == "scanned_pages":
        source = format_count(len(request.source_paths), "scanned page")
    else:
        source = source_summary(selection)
    unlock = unlock_input_summary(request)
    folder = display_path(request.output_dir) if request.output_dir is not None else None
    if folder is None:
        destination = "missing"
    elif "REPLACE_RECOVERY_OUTPUT_EXISTS" in errors:
        destination = "blocked"
    else:
        destination = "ready"
    shards = f"{request.recovery_document_count} shards"
    threshold = f"any {request.recovery_threshold} can restore"
    items = [
        ("Existing backup", source),
        ("Unlock", unlock),
        ("Destination", folder or "Not selected"),
        ("Existing backup files", "Left unchanged"),
    ]
    if request.create_passphrase_recovery:
        replacements = request.passphrase_replacement_count
        if replacements is None:
            items.append((shards, threshold))
        else:
            items.append(("Passphrase replacement shards", format_count(replacements, "shard")))
    signing = _signing_key_shards(request)
    if request.makes_signing_key_sheets:
        items.append(("Signing-key shards", signing))
    if files := request.signing_key_recovery_payload_files:
        items.append(("Existing key payloads", format_count(len(files), "file")))

    custom = any(warning.section == "recovery" for warning in warnings)
    return output.confirm(
        preview=preview,
        yes=yes,
        job="Replace recovery documents",
        sections=(
            ("Existing backup", "ready" if selection else "missing", source),
            (
                "Unlock existing backup",
                "missing" if "REPLACE_RECOVERY_UNLOCK_REQUIRED" in errors else "ready",
                unlock,
            ),
            _scan_version(request),
            (
                "Save replacement shards to",
                destination,
                folder or "No output folder selected.",
            ),
            (
                "Signing-key recovery",
                "ready" if request.makes_signing_key_sheets else "warning",
                signing,
            ),
            (
                "Shards",
                "warning" if custom else "ready",
                f"{request.recovery_document_count} new shards; {threshold}",
            ),
        ),
        issues=issues,
        title="Replacement shards to create",
        items=items,
        warnings=warnings,
    )


def _signing_key_shards(request: ReplacementRecoveryRequest) -> str:
    if not request.makes_signing_key_sheets:
        return "No separate key shards"
    if request.signing_key_replacement_count is not None:
        return format_count(request.signing_key_replacement_count, "replacement shard")
    needed, count = request.signing_key_recovery_quorum()
    return f"{count} key shards; any {needed} can recover the key"


def _scan_version(request: ReplacementRecoveryRequest) -> tuple[str, str, str]:
    if not request.source_paths:
        return "Scan version", "ready", "Recovery text or backup payload"
    if request.expected_head_doc_hash is not None:
        return "Scan version", "ready", "Latest fingerprint provided"
    if request.allow_stale_head:
        return "Scan version", "warning", "Latest loaded version accepted"
    return "Scan version", "missing", "Confirm the scans contain the latest version"


__all__ = ["replace_recovery_docs"]
