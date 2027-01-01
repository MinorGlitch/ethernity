from __future__ import annotations

from pathlib import Path

import click

from ethernity.jobs.restore import service
from ethernity.jobs.shared import events, issue_codes
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.notices import WorkflowNotice
from ethernity.run import output
from ethernity.run.commands.recovery_inputs import (
    signature_source_summary,
    source_summary,
    unlock_input_summary,
)
from ethernity.run.execution import command_errors, request_with_defaults
from ethernity.run.passphrase import passphrase_options, resolve_passphrase

_TRUST_WORDS = {
    "matched_expected_head": "Matched the trusted full fingerprint",
    "internally_consistent": "Signatures valid; newer updates may be missing",
    "unauthenticated": "Restored without verifying authenticity",
}


@click.command()
@click.option(
    "--scan",
    "source_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="PDF, image, or folder containing backup scans.",
)
@click.option(
    "--recovery-text",
    "recovery_text_file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Recovery text file.",
)
@passphrase_options("Passphrase to unlock the backup.")
@click.option(
    "--recovery-document",
    "recovery_documents",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Printed recovery document path. Repeat for multiple documents.",
)
@click.option(
    "--payloads-file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing backup QR payloads.",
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
@click.option(
    "--recovery-payloads-file",
    "recovery_payload_files",
    multiple=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="File containing recovery document payloads. Repeat for multiple files.",
)
@click.option("--extension-index", type=click.IntRange(min=0), help="Restore one backup update.")
@click.option("--extension-doc-hash", help="Restore the backup update with this fingerprint.")
@click.option(
    "--expected-head",
    "expected_head_doc_hash",
    help="Expected latest backup fingerprint.",
)
@click.option("--allow-unsigned", is_flag=True, help="Allow unsigned legacy recovery payloads.")
@click.option(
    "--output",
    "output_path",
    type=click.Path(path_type=Path),
    help=(
        "New or empty folder for recovered files, including single-file backups. "
        "Defaults to the saved setting."
    ),
)
@click.option("--preview", is_flag=True, help="Preview the task without writing files.")
@click.option("--yes", is_flag=True, help="Run without interactive confirmation.")
@click.pass_context
def restore(
    ctx: click.Context,
    passphrase: str | None,
    passphrase_file: Path | None,
    extension_index: int | None,
    extension_doc_hash: str | None,
    preview: bool,
    yes: bool,
    **options: object,
) -> None:
    """Restore files."""

    with command_errors():
        request = request_with_defaults(
            ctx.obj,
            service.RestoreRequest,
            passphrase=resolve_passphrase(ctx, passphrase, passphrase_file),
            target=_restore_target(extension_index, extension_doc_hash),
            extension_index=extension_index,
            extension_doc_hash=extension_doc_hash,
            **options,
        )
        if not _confirm_restore(request, preview=preview, yes=yes):
            return
        with events.event_session(_report_cleanup_warning):
            result = service.restore(request)

    details = [("Verification", _TRUST_WORDS[result.trust_basis])]
    if result.signing_key_verified:
        details.append(("Signing key", "Verified against the trusted full fingerprint"))
    output.print_result(
        "Files restored.",
        result.output_paths,
        (
            "Check the restored files before deleting any scans or backups. "
            "Compare with your originals if available.",
        ),
        details=details,
    )


def _report_cleanup_warning(event: events.Event) -> None:
    if (
        isinstance(event, WorkflowNotice)
        and event.code == issue_codes.RESTORE_PREVIOUS_FOLDER_RETAINED
    ):
        click.echo(f"Warning: {event.message}", err=True)


def _restore_target(
    extension_index: int | None,
    extension_doc_hash: str | None,
) -> service.RestoreTarget:
    if extension_index == 0:
        return "original"
    if extension_index is not None or extension_doc_hash is not None:
        return "specific_update"
    return "latest"


def _confirm_restore(request: service.RestoreRequest, *, preview: bool, yes: bool) -> bool:
    issues = request.issues()
    errors = {issue.code: issue.message for issue in issues if issue.severity == "error"}
    source = _source_summary(request)
    missing_source = errors.get("RESTORE_SOURCE_REQUIRED")
    unlock = unlock_input_summary(request)
    version = _version(request)
    signature = (
        "Unsigned legacy backups allowed"
        if request.allow_unsigned
        else "Trusted signatures required"
    )
    if request.output_path is None:
        status, destination = "missing", "No restore folder selected."
    elif "RESTORE_DESTINATION_INVALID" in errors:
        status, destination = "blocked", errors["RESTORE_DESTINATION_INVALID"]
    else:
        status, destination = "ready", display_path(request.output_path)
    return output.confirm(
        preview=preview,
        yes=yes,
        job="Restore",
        sections=(
            ("Backup source", "missing" if missing_source else "ready", missing_source or source),
            ("Unlock", "missing" if "RESTORE_UNLOCK_REQUIRED" in errors else "ready", unlock),
            ("Version", "ready", version),
            ("Destination", status, destination),
        ),
        issues=issues,
        title="Files to restore",
        items=(
            ("Backup source", source),
            (
                "Latest fingerprint",
                "Not provided" if request.expected_head_doc_hash is None else "Provided",
            ),
            ("Unlock", unlock),
            ("Version", version),
            ("Signature check", signature),
            (
                "Verification source",
                signature_source_summary(request.auth_text_file, request.auth_payloads_file),
            ),
        ),
        warnings=request.warnings(),
    )


def _source_summary(request: service.RestoreRequest) -> str:
    selection = request.source_selection()
    if selection is not None and selection.source_kind == "recovery_inputs":
        return source_summary(selection)
    if request.source_paths:
        return format_count(len(request.source_paths), "scanned page")
    if request.recovery_text_file is not None:
        return f"Recovery text: {display_path(request.recovery_text_file)}"
    if request.payloads_file is not None:
        return f"Backup payload file: {display_path(request.payloads_file)}"
    return "Load scanned pages, paste recovery text, or load a backup payload file."


def _version(request: service.RestoreRequest) -> str:
    if request.target == "original":
        return "Initial backup only"
    if request.target == "latest":
        return "Newest loaded version"
    if request.extension_index is not None:
        return f"Update {request.extension_index}"
    return "Version matching fingerprint"


__all__ = ["restore"]
