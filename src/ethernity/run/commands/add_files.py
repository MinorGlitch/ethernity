from __future__ import annotations

from pathlib import Path

import click

from ethernity.crypto.sharding import MAX_SHARES
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import service
from ethernity.jobs.add_files.execution import AssessedAddFilesRun
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared.file_summary import display_path
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.page_sizes import paper_size_names, resolve_paper_size
from ethernity.run import output
from ethernity.run.commands.recovery_inputs import (
    signature_source_summary,
    source_summary,
    unlock_input_summary,
)
from ethernity.run.execution import command_errors
from ethernity.run.passphrase import passphrase_options, resolve_passphrase


@click.command("add-files")
@click.option(
    "--scan",
    "source_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="Backup PDF, image, or folder of documents. Repeat for multiple inputs.",
)
@click.option(
    "--recovery-text",
    "recovery_text_file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Recovery text file containing the backup documents.",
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
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help=(
        "New folder for the update documents. Defaults to "
        "backup-<original-id>-update-<number> in the current directory."
    ),
)
@click.option(
    "--input",
    "input_paths",
    multiple=True,
    type=click.Path(exists=False, path_type=Path),
    help="File to add or replace. Repeat for multiple files.",
)
@click.option(
    "--input-dir",
    "input_dirs",
    multiple=True,
    type=click.Path(file_okay=False, exists=False, path_type=Path),
    help="Folder to add or replace. Repeat for multiple folders.",
)
@click.option(
    "--base-dir",
    type=click.Path(file_okay=False, path_type=Path),
    help="Base folder used for relative paths in the update.",
)
@passphrase_options("Passphrase to unlock the backup.")
@click.option(
    "--update-mode",
    type=click.Choice([mode.value for mode in UpdateMode]),
    help=(
        "Choose for the first update only. Cumulative (default) needs the original and latest "
        "update; incremental can print less but needs every update. "
        "Existing series keep their mode."
    ),
)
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
    "--new-recovery-sheets/--no-new-recovery-sheets",
    "create_recovery_sheets",
    default=False,
    help="After publishing, create passphrase shards bound to the root backup.",
)
@click.option(
    "--recovery-threshold",
    type=click.IntRange(min=1, max=MAX_SHARES),
    default=2,
    show_default=True,
    help="How many of the new shards will be needed.",
)
@click.option(
    "--recovery-count",
    "recovery_sheet_count",
    type=click.IntRange(min=1, max=MAX_SHARES),
    default=3,
    show_default=True,
    help="How many new shards to create.",
)
@click.option("--qr-chunk-size", type=click.IntRange(min=1), help="Payload bytes per QR chunk.")
@click.option("--paper", "paper_size", type=click.Choice(paper_size_names()))
@click.option("--design", help="Built-in render style; otherwise use the saved style.")
@click.option("--preview", is_flag=True, help="Preview the task without writing files.")
@click.option("--yes", is_flag=True, help="Run without interactive confirmation.")
@click.pass_context
def add_files(
    ctx: click.Context,
    passphrase: str | None,
    passphrase_file: Path | None,
    update_mode: str | None,
    paper_size: str | None,
    preview: bool,
    yes: bool,
    **options: object,
) -> None:
    """Add or replace files in an existing backup."""

    with command_errors():
        request = AddFilesRequest.model_validate(
            {
                **options,
                "config_path": ctx.obj.config_path,
                "passphrase": resolve_passphrase(ctx, passphrase, passphrase_file),
                "update_mode": UpdateMode(update_mode) if update_mode is not None else None,
                "paper_size": resolve_paper_size(paper_size).name
                if paper_size is not None
                else None,
            }
        )
        assessed = _confirm_add_files(request, preview=preview, yes=yes)
        if assessed is None:
            return
        execution = service.add_files(request)
    _print_update(request, assessed, execution)


def _confirm_add_files(
    request: AddFilesRequest, *, preview: bool, yes: bool
) -> AssessedAddFilesRun | None:
    issues = service.prepare_review(request, force=True)
    assessment = request.assessment
    assessed = assessment.assessed if assessment else None
    destination = request.resolved_output_dir()
    folder = display_path(destination) if destination is not None else None
    selection = request.source_selection()
    source = (
        source_summary(selection)
        if selection
        else "Choose backup documents, printed text, or exported data."
    )
    files = output.selected_paths_summary(
        input_paths=request.input_paths,
        input_dirs=request.input_dirs,
        base_dir=assessed.prepared.request.base_dir if assessed else request.base_dir,
        empty_label="No files selected.",
    )
    unlock = unlock_input_summary(request)
    mode = request.resolved_update_mode()
    if request.expected_head_doc_hash is not None:
        freshness = "Latest fingerprint provided"
    elif request.allow_stale_head:
        freshness = "Newest loaded version accepted"
    else:
        freshness = "Confirm the loaded documents contain the latest version"
    shards = (
        f"{request.recovery_sheet_count} new shards, {request.recovery_threshold} needed to restore"
        if request.create_recovery_sheets
        else "No new shards"
    )

    items = [
        ("Backup source", source),
        ("Files", files),
        ("Unlock", unlock),
        (
            "Destination",
            folder or "Automatic folder named for the original backup and update number",
        ),
        ("Backup version", freshness),
        (
            "Verification source",
            signature_source_summary(request.auth_text_file, request.auth_payloads_file),
        ),
        ("Shards", shards),
        ("Update mode", mode.value.capitalize() if mode else "Detected from existing series"),
        ("New documents", "Backup update and recovery guide"),
    ]
    if assessment is not None and assessed is not None:
        items.extend(_plan_rows(assessed, destination))
        if assessment.recovery_sheet_output_dir is not None:
            items.append(("Shard folder", str(assessment.recovery_sheet_output_dir)))
    if request.qr_chunk_size is not None:
        items.append(("QR density", f"{request.qr_chunk_size} bytes"))

    statuses = _statuses(request, issues)
    confirmed = output.confirm(
        preview=preview,
        yes=yes,
        job="Add Files",
        sections=(
            ("Current backup", statuses["source"], source),
            ("Files to add or replace", statuses["files"], files),
            ("Unlock backup", statuses["unlock"], unlock),
            ("Backup version", statuses["freshness"], freshness),
            (
                "Save update to",
                statuses["output"],
                folder or "Automatic folder in the current directory",
            ),
            ("Advanced", statuses["advanced"], _advanced(request, assessed, shards)),
        ),
        issues=issues,
        title="Backup update to create",
        items=items,
        warnings=request.warnings(),
    )
    if not confirmed:
        return None
    if assessed is None:
        raise ValueError("The update could not be prepared for review.")
    return assessed


def _statuses(request: AddFilesRequest, issues: tuple[TaskIssue, ...]) -> dict[str, str]:
    codes = {issue.code for issue in issues}
    statuses = {
        "source": "missing" if "ADD_FILES_SOURCE_REQUIRED" in codes else "ready",
        "files": "missing" if "ADD_FILES_INPUT_REQUIRED" in codes else "ready",
        "unlock": "missing" if "ADD_FILES_UNLOCK_REQUIRED" in codes else "ready",
        "freshness": "ready" if request.answered else "missing",
        "output": "ready",
        "advanced": "warning" if request.qr_chunk_size is not None else "optional",
    }
    if issue := request.assessment_issue:
        statuses[issue.section or "source"] = "blocked"
    return statuses


def _advanced(request: AddFilesRequest, assessed: AssessedAddFilesRun | None, shards: str) -> str:
    if assessed:
        config = assessed.output_settings.config
        return f"{shards}, {config.paper_size} {config.design_name}"
    parts = [shards]
    if request.base_dir is not None:
        parts.append(f"base {display_path(request.base_dir)}")
    if request.qr_chunk_size is not None:
        parts.append(f"QR {request.qr_chunk_size} bytes")
    return ", ".join(parts)


def _plan_rows(assessed: AssessedAddFilesRun, destination: Path | None) -> list[tuple[str, str]]:
    prepared, encrypted = assessed.prepared, assessed.encrypted
    stats, settings = encrypted.built.stats, assessed.output_settings
    config = settings.config
    return [
        ("Next update", f"{prepared.next_index:02d}"),
        ("Recovery chain", _chain(prepared.plan.update_mode, prepared.next_index)),
        (
            "File changes",
            f"{len(prepared.changed_paths)} changed, {len(prepared.new_paths)} new, "
            f"{len(prepared.unchanged_paths)} unchanged",
        ),
        ("Chunk reuse", f"{stats.new_chunks} new, {stats.reused_chunks} reused"),
        ("Parent fingerprint", prepared.plan.parent.head_doc_hash.hex()),
        ("New fingerprint", encrypted.doc_hash.hex()),
        ("Update folder", str(destination)),
        (
            "Print layout",
            f"{config.paper_size}, {config.design_name}, {settings.qr_chunk_size} bytes per QR",
        ),
    ]


def _chain(mode: UpdateMode, index: int) -> str:
    if mode == UpdateMode.CUMULATIVE:
        return (
            f"Keep the original backup and update {index:02d}, plus your shards and kit. "
            "Earlier updates are only needed to restore earlier versions."
        )
    return f"Recovery requires the original backup and updates 01 through {index:02d}."


def _print_update(
    request: AddFilesRequest,
    assessed: AssessedAddFilesRun,
    execution: service.AddFilesExecutionResult,
) -> None:
    result = execution.executed
    prepared, encrypted = assessed.prepared, assessed.encrypted
    stats = encrypted.built.stats
    mode = prepared.plan.update_mode
    details = [
        ("Update mode", mode.value),
        ("Update index", str(result.index)),
        ("Document ID", result.doc_id.hex()),
        ("New full fingerprint", execution.doc_hash),
        ("Parent update index", str(prepared.plan.parent.head_index)),
        ("Parent full fingerprint", prepared.plan.parent.head_doc_hash.hex()),
        ("Update output folder", str(result.final_dir)),
        ("Changed paths", str(len(prepared.changed_paths))),
        ("New paths", str(len(prepared.new_paths))),
        ("Unchanged selected paths", str(len(prepared.unchanged_paths))),
        ("Included file bytes", str(stats.file_bytes)),
        ("New chunks", str(stats.new_chunks)),
        ("Reused chunks", str(stats.reused_chunks)),
        ("Update payload bytes", str(encrypted.plaintext_size)),
        ("Encrypted update bytes", str(len(encrypted.ciphertext))),
    ]
    steps = []
    message = f"Added files as backup update {result.index:02d}"
    sheets = execution.recovery_sheets
    if execution.partial:
        message += ", but shards were not created"
        details.append(("Shards", f"Not created: {sheets.error}"))
        steps.append(
            "The update is saved. Use Replace shards with its new fingerprint "
            "to create the missing shards. Do not repeat Add files."
        )
    elif sheets.status == "created":
        details.append(
            (
                "Shards",
                f"{request.recovery_sheet_count} created; "
                f"{request.recovery_threshold} needed to restore",
            )
        )
        steps.append("Keep the new shards separate from the backup and from one another.")
    output.print_result(
        f"{message}.",
        execution.output_paths,
        (
            *steps,
            _chain(mode, result.index),
            "Use Rebuild to combine the backup and updates into a new set of documents.",
            "Save the new fingerprint as the expected latest version before the next update.",
            "Print every new PDF at 100% (actual size).",
            "Test recovery from scans of the new pages with the reusable recovery kit.",
        ),
        details=details,
        style="yellow" if execution.partial else "green",
    )


__all__ = ["add_files"]
