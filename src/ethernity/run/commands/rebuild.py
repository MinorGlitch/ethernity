from __future__ import annotations

import sys
from pathlib import Path

import click

from ethernity.jobs.rebuild import service
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.output_checks import planned_backup_output
from ethernity.run import output
from ethernity.run.commands import flags
from ethernity.run.commands.recovery_inputs import (
    recovery_options,
    signature_source_summary,
    unlock_input_summary,
)
from ethernity.run.execution import command_errors, request_with_defaults
from ethernity.run.passphrase import passphrase_options


@click.command()
@click.option(
    "--backup-folder",
    type=click.Path(file_okay=False, path_type=Path),
    help="Generated backup folder to rebuild from.",
)
@click.option(
    "--scan",
    "source_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Printed/scanned backup source. Repeat for multiple paths.",
)
@click.option(
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Parent folder for the rebuilt backup-<id> folder.",
)
@passphrase_options("Passphrase to unlock the backup.")
@click.option(
    "--recovery-document",
    "recovery_documents",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Recovery document path. Repeat for multiple documents.",
)
@click.option(
    "--recovery-payloads-file",
    "recovery_payload_files",
    multiple=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing recovery document payloads. Repeat for multiple files.",
)
@click.option(
    "--auth-text",
    "--auth-fallback-file",
    "auth_text_file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Authentication recovery text file.",
)
@click.option(
    "--auth-payloads-file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing authentication payloads.",
)
@flags.qr_chunk_size
@click.option(
    "--expected-head",
    "expected_head_doc_hash",
    help="Expected latest backup fingerprint.",
)
@click.option(
    "--allow-stale-head",
    is_flag=True,
    help="Accept that the loaded documents may omit a newer version.",
)
@click.option(
    "--allow-printed-passphrase",
    is_flag=True,
    help="Allow printing the passphrase in the guide if no shards are inherited.",
)
@flags.paper
@flags.design
@flags.preview
@flags.yes
@click.pass_context
def rebuild(
    ctx: click.Context,
    passphrase: str | None,
    passphrase_file: Path | None,
    preview: bool,
    yes: bool,
    **options: object,
) -> None:
    """Rebuild a backup from its latest recoverable state."""

    with command_errors():
        request = request_with_defaults(
            ctx.obj,
            RebuildRequest,
            **recovery_options(ctx, passphrase, passphrase_file, **options),
        )
        if not _confirm_rebuild(request, preview=preview, yes=yes):
            return
        result = service.rebuild(request, confirm_printed_passphrase=_confirm_printed_passphrase)

    backup = result.backup
    if backup.shard_paths:
        recovery = (
            "Test recovery from scans of the new backup and shards before "
            "retiring the old documents.",
            "Keep the shards with the matching backup version.",
        )
    else:
        recovery = (
            "Test recovery from scans of the new backup before retiring the old documents.",
            "The guide contains the passphrase. Store it separately from the backup.",
        )

    signing = (
        "The signing key is preserved."
        if result.signing_key_preserved
        else "A new signing key was created."
    )
    output.print_result(
        "Backup rebuilt.",
        backup.output_paths,
        (
            "Print every new PDF at 100% (actual size).",
            *recovery,
            f"The rebuilt backup uses the same passphrase. {signing}",
            "Use Create backup when you need a new passphrase or signing key.",
        ),
        details=(("Full fingerprint", backup.doc_hash.hex()),)
        if backup.doc_hash is not None
        else (),
    )


def _confirm_printed_passphrase() -> bool:
    if not sys.stdin.isatty():
        raise click.ClickException(
            "No recovery shards were inherited. Use --allow-printed-passphrase to print "
            "the passphrase in the guide."
        )
    return click.confirm(
        "The guide will contain the passphrase and can unlock the backup. Print it?",
        default=False,
    )


def _confirm_rebuild(request: RebuildRequest, *, preview: bool, yes: bool) -> bool:
    issues, warnings = request.issues(), request.warnings()
    blocked = {issue.section for issue in issues}
    source = _source(request)
    unlock = unlock_input_summary(request.inputs)
    if request.expected_head_doc_hash is not None:
        freshness = "Latest fingerprint provided"
    elif request.allow_stale_head:
        freshness = "Latest loaded version accepted"
    else:
        freshness = "Confirm the loaded documents contain the latest version"

    destination = None
    if request.output_dir is not None:
        destination = display_path(planned_backup_output(request.output_dir))
    signature = signature_source_summary(
        request.inputs.auth_text_file, request.inputs.auth_payloads_file
    )
    items = [
        ("Existing backup", source),
        ("Unlock", unlock),
        ("Backup version", freshness),
        ("Verification source", signature),
        ("Destination", destination or "Not selected"),
        ("Existing backup files", "Left unchanged"),
        ("Credentials", "Same passphrase, new signing key only if sealed"),
        ("New documents", "Backup, recovery guide and any inherited shards"),
        (
            "Passphrase in guide",
            "Approved if no shards are inherited"
            if request.allow_printed_passphrase
            else "Needs consent if no shards are inherited",
        ),
    ]
    if request.qr_chunk_size is not None:
        items.append(("QR density", f"{request.qr_chunk_size} bytes"))

    advanced = "optional" if request.qr_chunk_size is None else "warning"
    if "advanced" in blocked:
        advanced = "blocked"
    return output.confirm(
        job="Rebuild",
        preview=preview,
        yes=yes,
        sections=(
            ("Existing backup", "missing" if "source" in blocked else "ready", source),
            ("Unlock backup", "missing" if "unlock" in blocked else "ready", unlock),
            (
                "Backup version",
                "ready"
                if request.expected_head_doc_hash is not None or request.allow_stale_head
                else "missing",
                freshness,
            ),
            (
                "Save rebuilt backup to",
                "missing" if destination is None else "blocked" if "output" in blocked else "ready",
                destination or "Choose a parent folder.",
            ),
            ("Advanced", advanced, _advanced(request, signature)),
        ),
        issues=issues,
        title="Rebuilt backup to create",
        items=items,
        warnings=warnings,
    )


def _source(request: RebuildRequest) -> str:
    if request.backup_folder is not None:
        if request.inputs.source_paths:
            return "Choose a folder or scans, not both"
        return display_path(request.backup_folder)
    if request.inputs.source_paths:
        return format_count(len(request.inputs.source_paths), "scanned page")
    return "Choose a backup folder or scanned pages."


def _advanced(request: RebuildRequest, signature: str) -> str:
    if not (
        request.backup_folder
        or request.inputs.source_paths
        or request.inputs.auth_text_file
        or request.inputs.auth_payloads_file
    ):
        signature = "Verification available after loading a backup"
    if request.qr_chunk_size is None:
        return f"{signature}, QR from settings"
    return f"{signature}, QR {request.qr_chunk_size} bytes"


__all__ = ["rebuild"]
