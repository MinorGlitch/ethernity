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

"""Resolve Add Files rendering and publication settings."""

from __future__ import annotations

from ethernity.config import apply_render_style, load_app_config
from ethernity.crypto.signing import derive_public_key
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.shared import issue_codes

from .models import (
    ExtensionOutputSettings,
    PreparedAddFilesRun,
)


def resolve_add_files_output_settings(
    prepared: PreparedAddFilesRun,
) -> ExtensionOutputSettings:
    """Resolve render and publication settings for an authenticated extension."""

    config = apply_render_style(
        load_app_config(prepared.request.config_path, paper_size=prepared.request.paper_size),
        prepared.request.design,
    )
    sign_pub = derive_public_key(prepared.source.signing_seed)
    qr_chunk_size = resolve_qr_chunk_size(
        requested=prepared.request.qr_chunk_size,
        default=config.qr_chunk_size,
    )

    return ExtensionOutputSettings(
        config=config,
        qr_chunk_size=qr_chunk_size,
        qr_payload_codec=config.cli_defaults.add_files.qr_payload_codec,
        sign_pub=sign_pub,
    )


def resolve_qr_chunk_size(requested: int | None, default: int) -> int:
    qr_chunk_size = default if requested is None else requested
    if qr_chunk_size <= 0:
        raise AddFilesError(
            code=issue_codes.ADD_FILES_RENDER_OPTIONS_INVALID,
            message="Add Files QR chunk size must be a positive integer",
        )
    return qr_chunk_size
