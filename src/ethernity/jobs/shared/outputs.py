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

"""Write backup and recovery outputs to disk or stdout safely."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unicodedata
import uuid
from collections.abc import Sequence
from pathlib import Path

from ethernity.core.paths import expand_user_path
from ethernity.core.validation import normalize_path
from ethernity.jobs.shared import issue_codes
from ethernity.jobs.shared.events import Destination, FilesWritten, emit_finalizing, report
from ethernity.jobs.shared.notices import send_notice
from ethernity.publication import (
    PublicationDurability,
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)

__all__ = [
    "backup_output_path",
    "commit_prepared_output_dir",
    "discard_prepared_output_dir",
    "ensure_directory",
    "prepare_backup_output_dir",
    "validate_recovery_directory",
    "write_recovered_outputs",
]


def _is_posix() -> bool:
    return os.name == "posix"


def _harden_dir_permissions(path: Path) -> None:
    """Apply restrictive directory permissions on POSIX systems."""

    if not _is_posix():
        return
    try:
        path.chmod(0o700)
    except OSError:
        return


def _harden_file_permissions(path: Path) -> None:
    """Apply restrictive file permissions on POSIX systems."""

    if not _is_posix():
        return
    try:
        path.chmod(0o600)
    except OSError:
        return


def ensure_directory(path: str | Path, *, exist_ok: bool) -> Path:
    """Create an output directory and harden its permissions."""

    directory = Path(expand_user_path(path, preserve_stdin=False) or "")
    existed = directory.exists()
    directory.mkdir(parents=True, exist_ok=exist_ok, mode=0o700)
    if not existed:
        _harden_dir_permissions(directory)
    return directory


def backup_output_path(parent_dir: str | Path | None, doc_id_hex: str) -> Path:
    """Place every standalone backup in its own folder under the chosen parent."""

    parent = Path(expand_user_path(parent_dir, preserve_stdin=False) or ".")
    return parent / f"backup-{doc_id_hex}"


def prepare_backup_output_dir(
    parent_dir: str | Path | None,
    doc_id_hex: str,
) -> tuple[str, str]:
    """Stage a new backup beside its final folder inside the selected parent."""

    final_dir = backup_output_path(parent_dir, doc_id_hex)
    if final_dir.exists() or final_dir.is_symlink():
        raise ValueError(
            f"backup output already exists: {final_dir}; choose a different parent folder"
        )
    ensure_directory(final_dir.parent, exist_ok=True)
    staging_dir = create_sibling_staging_dir(final_dir)
    _harden_dir_permissions(staging_dir)
    return str(final_dir), str(staging_dir)


def commit_prepared_output_dir(
    staging_dir: str | Path,
    final_dir: str | Path,
    *,
    durability: PublicationDurability = "best-effort",
) -> str:
    """Promote a staged output directory into place."""

    report(Destination(Path(final_dir).absolute()))
    emit_finalizing()
    return str(
        promote_staged_directory(
            staging_dir,
            final_dir,
            durability=durability,
        )
    )


def discard_prepared_output_dir(staging_dir: str | Path | None) -> None:
    """Remove a staged output directory when a render fails."""

    discard_staging_directory(staging_dir)


def _safe_join(base: Path, relative: str) -> Path:
    """Join a manifest path under a base directory after path normalization checks."""

    relative = normalize_path(relative, label="output path")
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"unsafe output path: {relative}")
    path = base / rel
    ensure_directory(path.parent, exist_ok=True)
    return path


def write_recovered_outputs(
    output_path: str | None,
    entries: Sequence[tuple[object, bytes]],
    *,
    single_entry_output_is_directory: bool = False,
) -> tuple[Path, ...]:
    """Write recovered entries and return their final paths in manifest order."""

    if not entries:
        raise ValueError("no payloads to write")
    if not output_path:
        if len(entries) != 1:
            raise ValueError("multiple files require --output to specify a directory")
        emit_finalizing()
        sys.stdout.buffer.write(entries[0][1])
        return ()

    target = Path(output_path).expanduser()
    if len(entries) == 1 and not single_entry_output_is_directory:
        try:
            directory = target.is_dir()
        except OSError:
            directory = False
        if not directory:
            emit_finalizing()
            ensure_directory(target.parent, exist_ok=True)
            _write_atomic_file(target, entries[0][1])
            return (target,)
    return _write_recovered_directory_outputs(target, entries)


def _write_atomic_file(path: Path, data: bytes) -> None:
    """Write a file atomically in place."""

    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        _harden_file_permissions(temp_path)
        temp_path.replace(path)
        _harden_file_permissions(path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def validate_recovery_directory(base_dir: Path, *, destination: Path | None = None) -> bool:
    """Check the folder on disk and report its user-facing name during rollback."""
    destination = destination or base_dir
    destination_exists = base_dir.exists()
    if destination_exists and not base_dir.is_dir():
        raise ValueError(f"output path is not a directory: {destination}")
    if destination_exists and any(base_dir.iterdir()):
        raise ValueError(
            f"output directory already exists and is not empty: {destination}; "
            "use a new or empty --output directory"
        )
    return destination_exists


def _write_recovered_directory_outputs(
    base_dir: Path,
    entries: Sequence[tuple[object, bytes]],
) -> tuple[Path, ...]:
    """Write recovered directory-style outputs via staging with rollback."""

    validate_recovery_directory(base_dir)
    ensure_directory(base_dir.parent, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{base_dir.name or 'recover'}.tmp-", dir=str(base_dir.parent))
    )
    _harden_dir_permissions(staging_dir)
    written_paths: list[Path] = []
    total = len(entries)
    try:
        _validate_recovered_output_paths(
            entries, case_sensitive=_is_directory_case_sensitive(staging_dir)
        )
        report(Destination(base_dir.absolute()))
        for index, (entry, data) in enumerate(entries):
            report(FilesWritten(index, total))
            relative_path = getattr(entry, "path", "payload.bin")
            staged_path = _safe_join(staging_dir, relative_path)
            _write_atomic_file(staged_path, data)
            written_paths.append(base_dir / relative_path)
        report(FilesWritten(total, total))
        emit_finalizing()
        _publish_recovered_directory(staging_dir, base_dir)
        return tuple(written_paths)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


def _publish_recovered_directory(staging_dir: Path, destination: Path) -> None:
    """Keep the original directory until the staged files have been published."""
    exists = validate_recovery_directory(destination)
    if _is_posix():
        # A single rename replaces an empty directory and refuses a nonempty one.
        staging_dir.replace(destination)
        return
    if not exists:
        staging_dir.rename(destination)
        return

    # Windows cannot rename over a directory. Keep its identity and permissions for rollback.
    original = destination.with_name(f".restore-{uuid.uuid4().hex}")
    destination.rename(original)
    try:
        # A writer could have added files between the check and the move.
        validate_recovery_directory(original, destination=destination)
        staging_dir.rename(destination)
    except BaseException:
        original.rename(destination)
        raise
    try:
        original.rmdir()
    except OSError:
        send_notice(
            report,
            issue_codes.RESTORE_PREVIOUS_FOLDER_RETAINED,
            f"Files restored. Could not remove the previous folder {original}",
        )


def _validate_recovered_output_paths(
    entries: Sequence[tuple[object, bytes]],
    *,
    case_sensitive: bool,
) -> None:
    """Reject output paths that would collide on the target filesystem."""

    if case_sensitive:
        return
    seen_paths: dict[tuple[str, ...], str] = {}
    for entry, _data in entries:
        relative_path = normalize_path(getattr(entry, "path", "payload.bin"), label="output path")
        key = tuple(
            unicodedata.normalize("NFC", part).casefold() for part in relative_path.split("/")
        )
        previous = seen_paths.get(key)
        if previous is None:
            seen_paths[key] = relative_path
            continue
        if previous != relative_path:
            raise ValueError(
                f"output paths collide on this filesystem: {previous!r} vs {relative_path!r}"
            )


def _is_directory_case_sensitive(directory: Path) -> bool:
    """Return whether the target directory distinguishes file names by case."""

    probe_name = f".CaseSensitivityProbe-{uuid.uuid4().hex}"
    probe_path = directory / probe_name
    alternate_path = directory / probe_name.swapcase()
    try:
        probe_path.write_bytes(b"")
        return not alternate_path.exists()
    except OSError:
        return os.name != "nt"
    finally:
        probe_path.unlink(missing_ok=True)
