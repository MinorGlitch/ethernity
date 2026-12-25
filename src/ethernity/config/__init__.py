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

"""Load, resolve, and install Ethernity configuration."""

from ethernity.config.editing.models import (
    ConfigPatchError,
    ConfigSnapshot,
)
from ethernity.config.editing.service import (
    apply_config_patch,
    get_config_snapshot,
)
from ethernity.config.install import (
    ONBOARDING_FIELD_BACKUP_OUTPUT_DIR,
    ONBOARDING_FIELD_PAGE_SIZE,
    ONBOARDING_FIELD_PAYLOAD_CODEC,
    ONBOARDING_FIELD_QR_CHUNK_SIZE,
    ONBOARDING_FIELD_QR_ERROR_CORRECTION,
    ONBOARDING_FIELD_QR_PAYLOAD_CODEC,
    ONBOARDING_FIELD_RENDER_STYLE,
    ONBOARDING_FIELD_SHARDING,
    ONBOARDING_FIELDS,
    apply_first_run_defaults,
    clear_first_run_onboarding_marker,
    first_run_onboarding_configured_fields,
    first_run_onboarding_marker_path,
    first_run_onboarding_needed,
    init_user_config,
    list_render_styles,
    mark_first_run_onboarding_complete,
    migrate_existing_user_config,
    resolve_config_path,
    resolve_config_snapshot_path,
    resolve_render_style_path,
    resolve_writable_config_path,
    user_config_needs_init,
)
from ethernity.config.load import (
    apply_render_style,
    build_qr_config,
    load_app_config,
    load_cli_defaults,
)
from ethernity.config.paths import (
    DEFAULT_PAPER_SIZE,
    DEFAULT_RENDER_STYLE,
)
from ethernity.config.types import (
    AddFilesDefaults,
    AppConfig,
    BackupDefaults,
    CliDefaults,
    DebugDefaults,
    PageSize,
    PayloadCodec,
    QrErrorCorrection,
    QrPayloadCodec,
    RecoverDefaults,
    SigningKeyMode,
    UiDefaults,
    UpdateDefaults,
)

__all__ = [
    "AppConfig",
    "ConfigSnapshot",
    "BackupDefaults",
    "CliDefaults",
    "ConfigPatchError",
    "DebugDefaults",
    "AddFilesDefaults",
    "PageSize",
    "PayloadCodec",
    "QrErrorCorrection",
    "QrPayloadCodec",
    "RecoverDefaults",
    "SigningKeyMode",
    "UiDefaults",
    "UpdateDefaults",
    "DEFAULT_PAPER_SIZE",
    "DEFAULT_RENDER_STYLE",
    "resolve_config_snapshot_path",
    "resolve_config_path",
    "resolve_render_style_path",
    "resolve_writable_config_path",
    "ONBOARDING_FIELDS",
    "ONBOARDING_FIELD_BACKUP_OUTPUT_DIR",
    "ONBOARDING_FIELD_PAGE_SIZE",
    "ONBOARDING_FIELD_PAYLOAD_CODEC",
    "ONBOARDING_FIELD_QR_CHUNK_SIZE",
    "ONBOARDING_FIELD_QR_ERROR_CORRECTION",
    "ONBOARDING_FIELD_QR_PAYLOAD_CODEC",
    "ONBOARDING_FIELD_SHARDING",
    "ONBOARDING_FIELD_RENDER_STYLE",
    "apply_first_run_defaults",
    "clear_first_run_onboarding_marker",
    "first_run_onboarding_configured_fields",
    "first_run_onboarding_marker_path",
    "first_run_onboarding_needed",
    "init_user_config",
    "list_render_styles",
    "mark_first_run_onboarding_complete",
    "migrate_existing_user_config",
    "user_config_needs_init",
    "apply_config_patch",
    "apply_render_style",
    "build_qr_config",
    "get_config_snapshot",
    "load_app_config",
    "load_cli_defaults",
]
