#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

"""Backup diagnostics for the Textual app."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

from ethernity.crypto import signing as signing_module
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.formats import document_codec, payload_codec as payload_codec_module
from ethernity.formats.manifest import BackupFile, BackupManifest
from ethernity.formats.manifest_debug import (
    decode_manifest_debug_value,
    json_safe_debug_value,
)
from ethernity.render.recovery_lines import format_grouped_lines, format_hex_lines
from ethernity.tasks.models import TaskDiagnosticBlock, TaskDiagnostics
from ethernity.workflows.execution import BackupPreparation
from ethernity.workflows.shared.file_inputs import InputFile

# Only these may be shown where nobody asked for secrets. The others have the contents of the files
# in them, and the bytes of a whole backup, which hold the signing key. A new block stays out until
# it is named here.
_WITHOUT_SECRETS = (
    "Input entries",
    "Backup metadata (JSON)",
    "Backup metadata (CBOR)",
    "Signing Public Key (hex)",
)
_ERROR = "Preparation Error"
_KNOWN_ERRORS = {
    "": "There is nothing to show.",
    "FileNotFoundError": "A file you marked is gone.",
    "PermissionError": "A file you marked can't be read.",
}


def blocks_without_secrets(diagnostics: TaskDiagnostics) -> tuple[TaskDiagnosticBlock, ...]:
    """Keep the blocks that hold no secret, or say why there are none."""

    blocks = diagnostics.blocks
    shown = tuple(
        TaskDiagnosticBlock(title=title, content=block.content)
        for title in _WITHOUT_SECRETS
        for block in blocks
        if block.title == title
    )
    if shown:
        return shown
    # The text of the error can have anything in it, so only its kind is told.
    errors = (block.content for block in blocks if block.title == _ERROR)
    kind = next((error.partition(":")[0] for error in errors), "")
    words = _KNOWN_ERRORS.get(kind, f"Preparing it failed. The error: {kind}")
    return (TaskDiagnosticBlock(title="The backup can't be prepared", content=words),)


def build_backup_internals_diagnostics(
    prepared: BackupPreparation,
    *,
    passphrase: str | None,
) -> TaskDiagnostics:
    """Build a no-write snapshot for the backup diagnostics modal."""

    max_bytes = prepared.config.cli_defaults.debug.max_bytes
    sign_priv, sign_pub = signing_module.generate_signing_keypair()
    document, payload, manifest, manifest_bytes = _prepare_debug_document(prepared, sign_priv)
    masked_passphrase = (
        _format_masked_text_secret(passphrase)
        if passphrase is not None
        else "auto-generated during encryption"
    )
    blocks = [
        TaskDiagnosticBlock(
            title="Passphrase",
            content=f"Passphrase\n{masked_passphrase}",
            sensitive_content=(f"Passphrase\n{passphrase}" if passphrase is not None else None),
        ),
        TaskDiagnosticBlock(
            title="Backup metadata (JSON)",
            content=_manifest_json(manifest, reveal_sensitive=False),
            sensitive_content=_manifest_json(manifest, reveal_sensitive=True),
        ),
        TaskDiagnosticBlock(
            title="Backup metadata (CBOR)",
            content=_manifest_cbor_json(manifest, manifest_bytes, reveal_sensitive=False),
            sensitive_content=_manifest_cbor_json(manifest, manifest_bytes, reveal_sensitive=True),
        ),
        TaskDiagnosticBlock(title="Input entries", content=_input_entries(prepared.input_files)),
        TaskDiagnosticBlock(
            title="File data (hex)",
            content=_hexdump(payload, max_bytes=max_bytes),
        ),
        TaskDiagnosticBlock(
            title="Backup document (hex)",
            content=_hexdump(document, max_bytes=max_bytes),
        ),
        TaskDiagnosticBlock(
            title="File data (z-base-32)",
            content=_zbase32_preview(payload, max_bytes=max_bytes),
        ),
        TaskDiagnosticBlock(
            title="Signing Public Key (hex)",
            content="\n".join(format_hex_lines(sign_pub)),
        ),
        TaskDiagnosticBlock(
            title="Signing Private Key (hex)",
            content=_format_masked_bytes_secret(sign_priv),
            sensitive_content="\n".join(format_hex_lines(sign_priv)),
        ),
    ]
    return TaskDiagnostics(
        title="Backup diagnostics",
        blocks=tuple(blocks),
    )


def _prepare_debug_document(
    prepared: BackupPreparation,
    sign_priv: bytes,
) -> tuple[bytes, bytes, BackupManifest, bytes]:
    parts = [
        BackupFile(path=item.relative_path, data=item.data, mtime=item.mtime)
        for item in prepared.input_files
    ]
    manifest, payload = document_codec.build_manifest_and_payload(
        parts,
        sealed=prepared.plan.sealed,
        signing_seed=sign_priv if not prepared.plan.sealed else None,
        input_origin=prepared.input_origin,
        input_roots=prepared.input_roots,
    )
    encoded_payload, payload_codec = payload_codec_module.encode_payload_for_manifest(
        payload,
        mode=prepared.config.cli_defaults.backup.payload_codec,
    )
    manifest = replace(
        manifest,
        payload_codec=payload_codec,
    )
    manifest_bytes = document_codec.encode_manifest(manifest)
    document = document_codec.encode_backup_document(encoded_payload, manifest)
    return document, payload, manifest, manifest_bytes


def _manifest_json(manifest: BackupManifest, *, reveal_sensitive: bool) -> str:
    manifest_dict = json_safe_debug_value(manifest.to_dict())
    if (
        not reveal_sensitive
        and isinstance(manifest_dict, dict)
        and manifest.signing_seed is not None
    ):
        manifest_dict["signing_seed"] = _format_masked_bytes_secret(manifest.signing_seed)
    return json.dumps(manifest_dict, indent=2, sort_keys=True)


def _manifest_cbor_json(
    manifest: BackupManifest,
    manifest_bytes: bytes,
    *,
    reveal_sensitive: bool,
) -> str:
    decoded = decode_manifest_debug_value(manifest_bytes)
    if decoded is None:
        decoded = "(unable to decode manifest CBOR map)"
    if not reveal_sensitive and isinstance(decoded, dict) and manifest.signing_seed is not None:
        decoded["seed"] = _format_masked_bytes_secret(manifest.signing_seed)
    return json.dumps(
        {
            "manifest_cbor_bytes": len(manifest_bytes),
            "cbor": decoded,
        },
        indent=2,
        sort_keys=True,
    )


def _input_entries(input_files: tuple[InputFile, ...]) -> str:
    if not input_files:
        return "(no input files)"
    lines: list[str] = []
    for index, item in enumerate(input_files, start=1):
        source = str(item.source_path) if item.source_path is not None else "stdin"
        lines.append(f"{index}. {item.relative_path} ({len(item.data)} bytes) <- {source}")
    return "\n".join(lines)


def _hexdump(data: bytes, *, max_bytes: int | None) -> str:
    display, truncated = _truncate(data, max_bytes=max_bytes)
    if not display:
        return "(empty)"
    width = 16
    lines = []
    for offset in range(0, len(display), width):
        chunk = display[offset : offset + width]
        hex_part = " ".join(f"{byte:02x}" for byte in chunk)
        ascii_part = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in chunk)
        lines.append(f"{offset:08x}  {hex_part:<47}  |{ascii_part}|")
    if truncated:
        lines.append(_truncation_message(truncated))
    return "\n".join(lines)


def _zbase32_preview(data: bytes, *, max_bytes: int | None) -> str:
    display, truncated = _truncate(data, max_bytes=max_bytes)
    lines = format_grouped_lines(encode_zbase32(display), group_size=4, line_length=80)
    if truncated:
        lines.append(_truncation_message(truncated))
    return "\n".join(lines) if lines else "(empty)"


def _truncate(data: bytes, *, max_bytes: int | None) -> tuple[bytes, int]:
    if max_bytes is not None and max_bytes > 0 and len(data) > max_bytes:
        return data[:max_bytes], len(data) - max_bytes
    return data, 0


def _truncation_message(truncated: int) -> str:
    return f"... truncated {truncated} bytes"


def _format_masked_text_secret(secret: str) -> str:
    raw = secret.encode("utf-8", "strict")
    digest = hashlib.blake2b(raw, digest_size=8).hexdigest()
    return f"<masked chars={len(secret)} bytes={len(raw)} blake2b8={digest}>"


def _format_masked_bytes_secret(secret: bytes) -> str:
    digest = hashlib.blake2b(secret, digest_size=8).hexdigest()
    return f"<masked bytes={len(secret)} blake2b8={digest}>"
