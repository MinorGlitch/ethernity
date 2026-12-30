"""Descriptions of recovery inputs for command reviews."""

from __future__ import annotations

from pathlib import Path

from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.recovery.source_assessment import RecoveryTaskState, SourceSelection


def source_summary(selection: SourceSelection) -> str:
    sources = []
    if paths := selection.scan_paths:
        first = display_path(paths[0])
        sources.append(
            first if len(paths) == 1 else f"{len(paths)} items: {first} and {len(paths) - 1} more"
        )
    if selection.recovery_text_file is not None:
        sources.append(display_path(selection.recovery_text_file))
    if selection.payloads_file is not None:
        sources.append(display_path(selection.payloads_file))
    return "; ".join(sources)


def unlock_input_summary(inputs: RecoveryTaskState) -> str:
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
