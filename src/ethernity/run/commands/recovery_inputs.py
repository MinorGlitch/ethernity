"""Recovery options and descriptions for command reviews."""

from __future__ import annotations

from pathlib import Path

import click

from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.jobs.shared.recovery.source_assessment import SourceSelection
from ethernity.run.passphrase import resolve_passphrase


def recovery_options(
    ctx: click.Context, passphrase: str | None, passphrase_file: Path | None, **options: object
) -> dict[str, object]:
    """Group recovery flags into the inputs shared by all four jobs."""
    values = {key: options.pop(key) for key in RecoveryInputs.model_fields.keys() & options.keys()}
    values["passphrase"] = resolve_passphrase(ctx, passphrase, passphrase_file)
    return {**options, "inputs": RecoveryInputs.model_validate(values)}


def source_summary(selection: SourceSelection) -> str:
    sources = []
    if paths := selection.inputs.source_paths:
        first = display_path(paths[0])
        sources.append(
            first if len(paths) == 1 else f"{len(paths)} items: {first} and {len(paths) - 1} more"
        )
    if selection.inputs.recovery_text_file is not None:
        sources.append(display_path(selection.inputs.recovery_text_file))
    if selection.inputs.payloads_file is not None:
        sources.append(display_path(selection.inputs.payloads_file))
    return "; ".join(sources)


def unlock_input_summary(inputs: RecoveryInputs) -> str:
    if inputs.passphrase:
        return "Passphrase"
    if inputs.recovery_documents:
        return format_count(len(inputs.recovery_documents), "shard")
    if inputs.recovery_payload_files:
        return format_count(len(inputs.recovery_payload_files), "recovery data file")
    return "Choose an unlock method"


def signature_source_summary(auth_text_file: Path | None, auth_payloads_file: Path | None) -> str:
    if auth_text_file is not None:
        return f"Signature text: {display_path(auth_text_file)}"
    if auth_payloads_file is not None:
        return f"Signature payload: {display_path(auth_payloads_file)}"
    return "Loaded backup"
