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

"""Resolve and initialize user-facing config paths."""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ethernity.config._toml_support import (
    toml_quote as _toml_quote,
    upsert_table_key as _upsert_table_key,
    write_text_atomic as _write_text_atomic,
)
from ethernity.config.paths import (
    DEFAULT_CONFIG_PATH,
    DESIGNS_RESOURCE_ROOT,
    RENDER_STYLE_FILENAMES,
    SUPPORTED_RENDER_STYLES,
    ConfigPaths,
    build_config_paths,
)
from ethernity.config.types import (
    PageSize,
    PayloadCodec,
    QrErrorCorrection,
    QrPayloadCodec,
    SigningKeyMode,
)
from ethernity.config.value_constraints import QR_ERROR_LEVELS
from ethernity.core.app_paths import user_config_dir_path
from ethernity.page_sizes import resolve_paper_size

_DOTTED_BACKUP_KEY_RE = re.compile(r"^\s*defaults\.backup\.[A-Za-z0-9_-]+\s*=", re.MULTILINE)
_FIRST_RUN_ONBOARDING_MARKER_FILENAME = ".first_run_onboarding_v1.done"
_FIRST_RUN_ONBOARDING_MARKER_VERSION = 1

ONBOARDING_FIELD_RENDER_STYLE = "render_style"
ONBOARDING_FIELD_PAGE_SIZE = "page_size"
ONBOARDING_FIELD_BACKUP_OUTPUT_DIR = "backup_output_dir"
ONBOARDING_FIELD_QR_CHUNK_SIZE = "qr_chunk_size"
ONBOARDING_FIELD_QR_ERROR_CORRECTION = "qr_error_correction"
ONBOARDING_FIELD_SHARDING = "sharding"
ONBOARDING_FIELD_PAYLOAD_CODEC = "payload_codec"
ONBOARDING_FIELD_QR_PAYLOAD_CODEC = "qr_payload_codec"
ONBOARDING_FIELDS = (
    ONBOARDING_FIELD_RENDER_STYLE,
    ONBOARDING_FIELD_PAGE_SIZE,
    ONBOARDING_FIELD_BACKUP_OUTPUT_DIR,
    ONBOARDING_FIELD_QR_CHUNK_SIZE,
    ONBOARDING_FIELD_QR_ERROR_CORRECTION,
    ONBOARDING_FIELD_SHARDING,
    ONBOARDING_FIELD_PAYLOAD_CODEC,
    ONBOARDING_FIELD_QR_PAYLOAD_CODEC,
)


def _missing_config_error(path: Path) -> FileNotFoundError:
    return FileNotFoundError(errno.ENOENT, "config file not found", str(path))


ConfigMigration = Callable[[str], str | None]


@dataclass(frozen=True)
class ConfigMigrationStep:
    """A single text-based migration applied to user config files."""

    migration_id: str
    apply: ConfigMigration


def list_render_styles() -> dict[str, Path]:
    """List packaged built-in render styles."""

    package_root = DESIGNS_RESOURCE_ROOT
    if not package_root.exists():
        return {}

    styles: dict[str, Path] = {}
    for style_name in SUPPORTED_RENDER_STYLES:
        entry = package_root / style_name
        if not entry.is_dir():
            continue
        if not _is_render_style_dir(entry):
            continue
        styles[style_name] = entry
    return styles


def resolve_render_style_path(style: str) -> Path:
    """Resolve a built-in render style name to a concrete design directory."""

    name = style.strip()
    if not name:
        raise ValueError("render style cannot be empty")
    styles = list_render_styles()
    if name in styles:
        return styles[name]
    lowered = name.lower()
    for candidate, path in styles.items():
        if candidate.lower() == lowered:
            return path
    raise ValueError(f"unknown render style: {style}")


def _is_render_style_dir(path: Path) -> bool:
    """Return whether a directory contains the required built-in style files."""

    return all((path / filename).is_file() for filename in RENDER_STYLE_FILENAMES)


def init_user_config() -> Path:
    """Ensure user config exists and return the user config directory."""

    paths = build_config_paths()
    if not _ensure_user_config(paths):
        raise OSError(f"unable to create config dir at {paths.user_config_dir}")
    return paths.user_config_dir


def migrate_existing_user_config() -> None:
    """Add new options to the user's config file when there is one.

    Without this, a file from an older version gets them only once something is saved or run.
    """

    try:
        _migrate_user_config(build_config_paths().user_config_path)
    except (OSError, UnicodeDecodeError):
        # The file stays as it is. Whoever reads it says what is wrong with it.
        return


def user_config_needs_init() -> bool:
    """Return whether any required user config files are missing."""

    paths = build_config_paths()
    return any(not path.exists() for path in paths.user_required_files)


def resolve_config_path(path: str | Path | None = None) -> Path:
    """Resolve the TOML config path used by the application."""
    if path:
        return Path(path).expanduser()

    paths = build_config_paths()
    if _ensure_user_config(paths) and paths.user_config_path.exists():
        return paths.user_config_path
    return DEFAULT_CONFIG_PATH


def resolve_writable_config_path(path: str | Path | None = None) -> Path:
    """Resolve a writable config path, creating the default user config when needed."""

    if path:
        resolved = Path(path).expanduser()
        if not resolved.exists():
            raise _missing_config_error(resolved)
        return resolved

    paths = build_config_paths()
    if not _ensure_user_config(paths) or not paths.user_config_path.exists():
        raise OSError(f"unable to initialize user config at {paths.user_config_path}")
    return paths.user_config_path


def resolve_config_snapshot_path(path: str | Path | None = None) -> Path:
    """Resolve the config path used by read-only config inspection."""

    if path:
        resolved = Path(path).expanduser()
        if not resolved.exists():
            raise _missing_config_error(resolved)
        return resolved

    paths = build_config_paths()
    if paths.user_config_path.exists():
        return paths.user_config_path
    return DEFAULT_CONFIG_PATH


def first_run_onboarding_marker_path() -> Path:
    """Return the marker file path used to gate first-run onboarding prompts."""

    return user_config_dir_path() / _FIRST_RUN_ONBOARDING_MARKER_FILENAME


def first_run_onboarding_needed() -> bool:
    """Return whether first-run onboarding should be offered."""

    return _read_first_run_onboarding_marker_payload() is None


def first_run_onboarding_configured_fields() -> frozenset[str]:
    """Return onboarding-configured field identifiers from marker metadata."""

    payload = _read_first_run_onboarding_marker_payload()
    if payload is None:
        return frozenset()
    configured_fields = payload.get("configured_fields")
    if isinstance(configured_fields, frozenset):
        return configured_fields
    return frozenset()


def mark_first_run_onboarding_complete(*, configured_fields: set[str] | None = None) -> Path:
    """Persist the first-run onboarding completion marker and return its path."""

    marker_path = first_run_onboarding_marker_path()
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    normalized_fields = sorted(_normalize_onboarding_fields(configured_fields or set()))
    payload = {
        "version": _FIRST_RUN_ONBOARDING_MARKER_VERSION,
        "configured_fields": normalized_fields,
    }
    _write_text_atomic(marker_path, json.dumps(payload, sort_keys=True) + "\n")
    return marker_path


def clear_first_run_onboarding_marker() -> None:
    """Remove the onboarding completion marker when present."""

    marker_path = first_run_onboarding_marker_path()
    try:
        marker_path.unlink()
    except FileNotFoundError:
        return


def _read_first_run_onboarding_marker_payload() -> dict[str, object] | None:
    marker_path = first_run_onboarding_marker_path()
    if not marker_path.exists():
        return None
    try:
        payload = marker_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not payload:
        return None
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return {
        "configured_fields": _normalize_onboarding_fields(parsed.get("configured_fields")),
    }


def _normalize_onboarding_fields(values: object) -> frozenset[str]:
    if not isinstance(values, set | frozenset | list | tuple):
        return frozenset()
    configured: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        normalized = value.strip()
        if normalized in ONBOARDING_FIELDS:
            configured.add(normalized)
    return frozenset(configured)


def apply_first_run_defaults(
    path: str | Path | None,
    *,
    design: str,
    payload_codec: PayloadCodec,
    qr_payload_codec: QrPayloadCodec,
    qr_error_correction: QrErrorCorrection,
    page_size: PageSize,
    backup_output_dir: str | None,
    qr_chunk_size: int,
    shard_threshold: int | None,
    shard_count: int | None,
    signing_key_mode: SigningKeyMode | None,
    signing_key_shard_threshold: int | None = None,
    signing_key_shard_count: int | None = None,
) -> Path:
    """Apply first-run default selections into the resolved config file."""

    _ = resolve_render_style_path(design)
    if payload_codec not in {"auto", "raw", "gzip"}:
        raise ValueError("payload_codec must be 'auto', 'raw', or 'gzip'")
    if qr_payload_codec not in {"raw", "base64"}:
        raise ValueError("qr_payload_codec must be 'raw' or 'base64'")
    if qr_error_correction not in QR_ERROR_LEVELS:
        raise ValueError("qr_error_correction must be one of 'L', 'M', 'Q', or 'H'")
    resolved_page_size = resolve_paper_size(page_size).name
    if qr_chunk_size <= 0:
        raise ValueError("qr_chunk_size must be a positive integer")

    _validate_passphrase_shard_defaults(shard_threshold, shard_count)
    _validate_signing_shard_defaults(
        signing_key_mode,
        has_passphrase_shards=shard_threshold is not None,
        threshold=signing_key_shard_threshold,
        count=signing_key_shard_count,
    )

    config_path = resolve_config_path(path)
    original = config_path.read_text(encoding="utf-8")
    line_ending = "\r\n" if "\r\n" in original else "\n"

    updates = [
        ("render", "style", f'"{design}"'),
        ("defaults.backup", "payload_codec", f'"{payload_codec}"'),
        ("defaults.backup", "qr_payload_codec", f'"{qr_payload_codec}"'),
        ("qr", "error", f'"{qr_error_correction}"'),
        ("page", "size", f'"{resolved_page_size}"'),
        ("defaults.backup", "output_dir", _toml_quote(backup_output_dir or "")),
        ("qr", "chunk_size", str(qr_chunk_size)),
    ]
    shard_defaults = _first_run_shard_values(
        shard_threshold,
        shard_count,
        signing_key_mode,
        signing_key_shard_threshold,
        signing_key_shard_count,
    )
    updates.extend(("defaults.backup", key, value) for key, value in shard_defaults.items())
    updated = original
    for table, key, value in updates:
        updated = _upsert_table_key(updated, table=table, key=key, value=value)
    if not updated.endswith(("\n", "\r\n")):
        updated += line_ending
    _write_text_atomic(config_path, updated)
    return config_path


def _validate_passphrase_shard_defaults(threshold: int | None, count: int | None) -> None:
    if (threshold is None) != (count is None):
        raise ValueError("shard_threshold and shard_count must be set together")
    if threshold is not None and count is not None:
        _validate_shard_count_bounds(
            threshold, count, threshold_name="shard_threshold", count_name="shard_count"
        )


def _validate_signing_shard_defaults(
    mode: SigningKeyMode | None,
    *,
    has_passphrase_shards: bool,
    threshold: int | None,
    count: int | None,
) -> None:
    if mode not in {None, "embedded", "sharded"}:
        raise ValueError("signing_key_mode must be 'embedded', 'sharded', or None")
    if mode == "sharded" and not has_passphrase_shards:
        raise ValueError("signing_key_mode='sharded' requires passphrase sharding")
    if (threshold is None) != (count is None):
        raise ValueError(
            "signing_key_shard_threshold and signing_key_shard_count must be set together"
        )
    if threshold is not None and count is not None:
        if mode != "sharded":
            raise ValueError("signing key shard counts require signing_key_mode='sharded'")
        _validate_shard_count_bounds(
            threshold,
            count,
            threshold_name="signing_key_shard_threshold",
            count_name="signing_key_shard_count",
        )


def _validate_shard_count_bounds(
    threshold: int, count: int, *, threshold_name: str, count_name: str
) -> None:
    if threshold < 1:
        raise ValueError(f"{threshold_name} must be >= 1")
    if threshold > 255:
        raise ValueError(f"{threshold_name} must be <= 255")
    if count < threshold:
        raise ValueError(f"{count_name} must be >= {threshold_name}")
    if count > 255:
        raise ValueError(f"{count_name} must be <= 255")


def _first_run_shard_values(
    threshold: int | None,
    count: int | None,
    mode: SigningKeyMode | None,
    signing_threshold: int | None,
    signing_count: int | None,
) -> dict[str, str]:
    if threshold is None or count is None:
        mode = None
    else:
        mode = mode or "embedded"
    return {
        "shard_threshold": str(threshold or 0),
        "shard_count": str(count or 0),
        "signing_key_mode": _toml_quote(mode or ""),
        "signing_key_shard_threshold": str(signing_threshold or 0) if mode == "sharded" else "0",
        "signing_key_shard_count": str(signing_count or 0) if mode == "sharded" else "0",
    }


def _ensure_user_config(paths: ConfigPaths) -> bool:
    """Create user config when missing."""

    try:
        paths.user_config_dir.mkdir(parents=True, exist_ok=True)
        _copy_if_missing(DEFAULT_CONFIG_PATH, paths.user_config_path)
        _migrate_user_config(paths.user_config_path)
    except OSError:
        return False
    return True


def _migrate_user_config(path: Path) -> bool:
    """Apply backward-compatible migrations to an existing user config file."""

    original = path.read_text(encoding="utf-8")

    updated, applied = _apply_config_migrations(original, _CONFIG_MIGRATIONS)
    if not applied:
        return False

    backup_path = path.with_name(f"{path.name}.bak")
    if not backup_path.exists():
        shutil.copyfile(path, backup_path)

    # The file may be a link to one that is kept elsewhere. It stays one where that is possible.
    target = path.resolve()
    if not os.access(target.parent, os.W_OK):
        target = path
    newline = "\r\n" if b"\r\n" in path.read_bytes() else "\n"
    temp_path = target.with_name(f"{target.name}.tmp")
    temp_path.write_text(updated, encoding="utf-8", newline=newline)
    # A file that only its owner may read stays one.
    shutil.copymode(target, temp_path)
    temp_path.replace(target)
    return True


def _apply_config_migrations(
    text: str,
    migrations: tuple[ConfigMigrationStep, ...],
) -> tuple[str, tuple[str, ...]]:
    """Apply config migrations in order and return updated text and applied IDs."""

    current = text
    applied: list[str] = []
    for migration in migrations:
        candidate = migration.apply(current)
        if candidate is None or candidate == current:
            continue
        current = candidate
        applied.append(migration.migration_id)
    return current, tuple(applied)


def _inject_missing_backup_qr_payload_codec(text: str) -> str | None:
    """Insert a default `defaults.backup.qr_payload_codec` when absent."""

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None

    defaults = data.get("defaults")
    if defaults is not None and not isinstance(defaults, dict):
        return None
    backup = defaults.get("backup") if isinstance(defaults, dict) else None
    if backup is not None and not isinstance(backup, dict):
        return None
    if isinstance(backup, dict) and "qr_payload_codec" in backup:
        return None

    line_ending = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    config_line = 'qr_payload_codec = "raw"'
    dotted_config_line = 'defaults.backup.qr_payload_codec = "raw"'

    section_header = "[defaults.backup]"
    header_index = next(
        (idx for idx, line in enumerate(lines) if line.strip() == section_header), None
    )
    if header_index is not None:
        lines.insert(header_index + 1, config_line)
    elif backup is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([section_header, config_line])
    elif _DOTTED_BACKUP_KEY_RE.search(text):
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(dotted_config_line)
    else:
        return None

    return line_ending.join(lines) + line_ending


_UPDATES_TABLE = (
    "[updates]",
    "# true: the app asks GitHub once a day whether a new version is out. "
    '"ethernity run" never does.',
    "check = false",
)


def _add_missing_update_check(text: str) -> str | None:
    """Add `updates.check`, turned off, when it is absent."""

    try:
        updates = tomllib.loads(text).get("updates")
        if updates is None:
            separator = "\n" if text.strip() else ""
            return "\n".join((text.rstrip("\n") + separator, *_UPDATES_TABLE)).lstrip("\n") + "\n"
        if not isinstance(updates, dict) or "check" in updates:
            return None
        changed = _upsert_table_key(text, table="updates", key="check", value="false")
        # An inline table can't be added to this way.
        return changed if "check" in tomllib.loads(changed)["updates"] else None
    except tomllib.TOMLDecodeError:
        return None


def _add_missing_theme(text: str) -> str | None:
    """Add `ui.theme` and `ui.see_through`, with the usual look, when they are absent."""

    try:
        before = tomllib.loads(text)
        interface = before.get("ui", {})
        if not isinstance(interface, dict):
            return None
        usual = {"theme": "ethernity", "see_through": False}
        added = {key: value for key, value in usual.items() if key not in interface}
        changed = text
        for key, value in added.items():
            changed = _upsert_table_key(changed, table="ui", key=key, value=json.dumps(value))
        # An inline table can't be added to this way.
        done = tomllib.loads(changed) == {**before, "ui": {**interface, **added}}
    except tomllib.TOMLDecodeError:
        return None
    return changed if done and added else None


_CONFIG_MIGRATIONS: tuple[ConfigMigrationStep, ...] = (
    ConfigMigrationStep(
        migration_id="2026_03_defaults_backup_qr_payload_codec",
        apply=_inject_missing_backup_qr_payload_codec,
    ),
    ConfigMigrationStep(
        migration_id="2026_12_updates_check",
        apply=_add_missing_update_check,
    ),
    ConfigMigrationStep(migration_id="2026_12_ui_theme", apply=_add_missing_theme),
)


def _copy_if_missing(source: Path, dest: Path) -> None:
    """Copy a file only when the destination does not already exist."""

    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
