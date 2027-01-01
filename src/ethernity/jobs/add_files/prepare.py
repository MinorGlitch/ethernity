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

"""Prepare extension documents for publication."""

from __future__ import annotations

from pathlib import Path

from ethernity.crypto import encrypt_bytes_with_passphrase
from ethernity.crypto.document_identity import doc_id_and_hash_from_ciphertext
from ethernity.extensions.build import build_extension
from ethernity.extensions.resources import (
    require_chain_resource_limits,
    require_decoded_chunk_resource_limit,
)
from ethernity.extensions.staging import (
    create_extension_staging_paths,
    extension_output_directory_name,
)
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.models import (
    EncryptedExtension,
    ExtensionPublication,
    PreparedAddFilesRun,
)
from ethernity.jobs.add_files.planning import check_changes, open_update_source
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.scope import load_selected_scope
from ethernity.jobs.shared import issue_codes


def prepare_add_files_run(request: AddFilesRequest) -> PreparedAddFilesRun:
    """Validate an Add Files request and retain its authenticated chain state."""

    try:
        selected_input = load_selected_scope(request)
    except FileNotFoundError as exc:
        raise AddFilesError(
            code=issue_codes.NOT_FOUND, message=str(exc), details={"path": exc.filename}
        ) from exc
    except ValueError as exc:
        raise AddFilesError(code=issue_codes.INVALID_INPUT, message=str(exc)) from exc
    if selected_input is None:
        raise AddFilesError(
            code=issue_codes.ADD_FILES_INPUT_REQUIRED,
            message="Add Files requires at least one explicit file or folder selection",
        )
    source = open_update_source(request)
    diff = check_changes(source.chain, selected_input)

    # Keep only the reviewed choices, independent of later edits and session caches.
    output_dir = request.output_dir or Path.cwd() / extension_output_directory_name(
        source.chain.root_doc_hash, source.chain.head_index + 1
    )
    reviewed = AddFilesRequest.model_validate(
        {
            **request.model_dump(),
            "output_dir": output_dir,
            "base_dir": selected_input.base_dir_arg,
            "use_saved_base_dir": False,
        }
    )

    return PreparedAddFilesRun(
        request=reviewed, source=source, selected_input=selected_input, diff=diff
    )


def assemble_prepared_extension_document(
    prepared: PreparedAddFilesRun,
):
    """Assemble an extension document from a prepared Add Files request."""

    require_chain_resource_limits(
        document_count=prepared.source.document_count + 1,
        total_ciphertext_bytes=prepared.source.ciphertext_bytes,
        operation="extension append",
    )
    try:
        return build_extension(
            prepared.source.chain, prepared.selected_input, update_mode=prepared.source.update_mode
        )
    except ValueError as exc:
        raise AddFilesError(
            code=issue_codes.CHAIN_INVALID,
            message=f"extension candidate verification failed: {exc}",
        ) from exc


def encrypt_prepared_extension_document(
    prepared: PreparedAddFilesRun,
) -> EncryptedExtension:
    """Build and encrypt an extension document using the resolved chain passphrase."""

    built = assemble_prepared_extension_document(prepared)
    require_decoded_chunk_resource_limit(
        decoded_chunk_bytes=(
            prepared.source.chain.decoded_chunk_bytes + built.document.inline_chunk_raw_bytes
        ),
        operation="extension append",
    )
    plaintext = built.document.encode()
    ciphertext, _passphrase = encrypt_bytes_with_passphrase(
        plaintext,
        passphrase=prepared.source.passphrase,
    )
    require_chain_resource_limits(
        document_count=prepared.source.document_count + 1,
        total_ciphertext_bytes=prepared.source.ciphertext_bytes + len(ciphertext),
        operation="extension append",
    )
    doc_id, doc_hash = doc_id_and_hash_from_ciphertext(ciphertext)
    return EncryptedExtension(
        built=built,
        plaintext_size=len(plaintext),
        ciphertext=ciphertext,
        doc_id=doc_id,
        doc_hash=doc_hash,
    )


def prepare_extension_publish(
    prepared: PreparedAddFilesRun,
    *,
    encrypted: EncryptedExtension,
    nonce: str,
) -> ExtensionPublication:
    """Assign the staged output paths for one encrypted extension."""

    destination = prepared.request.output_dir
    if not destination:
        raise AddFilesError(
            code=issue_codes.RUNTIME_ERROR,
            message="Add Files requires an output directory",
        )
    paths = create_extension_staging_paths(
        destination,
        index=prepared.next_index,
        doc_id_hex=encrypted.doc_id.hex(),
        nonce=nonce,
    )
    return ExtensionPublication(
        prepared=prepared,
        encrypted=encrypted,
        paths=paths,
    )


__all__ = [
    "assemble_prepared_extension_document",
    "encrypt_prepared_extension_document",
    "prepare_add_files_run",
    "prepare_extension_publish",
]
