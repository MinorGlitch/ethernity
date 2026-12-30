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

"""Load selected files and calculate Add Files changes."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ethernity.core.validation import normalize_path
from ethernity.jobs.shared.file_inputs import InputFile, load_input_files

if TYPE_CHECKING:
    from ethernity.extensions.chain import ReconstructedFile
    from ethernity.jobs.add_files.request import AddFilesRequest


@dataclass(frozen=True)
class SelectedInputScope:
    """The selected files and the paths they cover in the backup."""

    base_dir_arg: Path | None
    input_files: tuple[InputFile, ...]
    exact_paths: tuple[str, ...]
    directory_prefixes: tuple[str, ...]

    def contains_path(self, path: str) -> bool:
        return path in self.exact_paths or any(
            not prefix or path == prefix or path.startswith(f"{prefix}/")
            for prefix in self.directory_prefixes
        )


@dataclass(frozen=True)
class InputScopeDiff:
    """Summary of desired local scope versus current backup files."""

    new_paths: tuple[str, ...]
    changed_paths: tuple[str, ...]
    unchanged_paths: tuple[str, ...]
    missing_paths: tuple[str, ...]
    ambiguous_path_aliases: tuple[tuple[str, str], ...] = ()


def load_selected_scope(request: AddFilesRequest) -> SelectedInputScope | None:
    """Load explicitly selected content without interpreting backup filenames."""

    base_dir_arg = request.resolved_base_dir()
    # The shared loader reserves the string "-" for stdin.
    files = tuple(map(str, request.input_paths))
    directories = tuple(request.input_dirs)
    if not files and not directories:
        return None

    input_files, base_dir, _, _ = load_input_files(
        files, directories, base_dir_arg, allow_stdin=True
    )
    exact_paths: set[str] = set()
    directory_prefixes: set[str] = set()
    for raw in files:
        if raw == "-":
            continue
        path = Path(raw).expanduser().resolve()
        selectors = directory_prefixes if path.is_dir() else exact_paths
        selectors.add(_relative_scope_selector(path, base_dir))
    for directory in directories:
        directory_prefixes.add(_relative_scope_selector(directory.expanduser().resolve(), base_dir))

    return SelectedInputScope(
        base_dir_arg=base_dir_arg,
        input_files=tuple(input_files),
        exact_paths=tuple(sorted(exact_paths)),
        directory_prefixes=tuple(sorted(directory_prefixes)),
    )


def _relative_scope_selector(path: Path, base_dir: Path | None) -> str:
    if base_dir is None:
        return normalize_path(path.name, label="relative path")
    if path == base_dir:
        return ""
    try:
        return normalize_path(path.relative_to(base_dir).as_posix(), label="relative path")
    except ValueError as exc:
        raise ValueError(f"selected scope path {path} is outside base dir {base_dir}") from exc


def summarize_scope_diff(
    current_state: Sequence[ReconstructedFile],
    scope: SelectedInputScope,
) -> InputScopeDiff:
    """Compare the selected local scope against the current reconstructed files."""

    current_files = {item.path: item for item in current_state}
    desired_by_path = {item.relative_path: item for item in scope.input_files}
    new_paths: list[str] = []
    changed_paths: list[str] = []
    unchanged_paths: list[str] = []
    for path, desired in sorted(desired_by_path.items()):
        current = current_files.get(path)
        if current is None:
            new_paths.append(path)
        elif current.data == desired.data and current.mtime == desired.mtime:
            unchanged_paths.append(path)
        else:
            changed_paths.append(path)

    missing_paths = sorted(
        path for path in current_files if path not in desired_by_path and scope.contains_path(path)
    )
    return InputScopeDiff(
        new_paths=tuple(new_paths),
        changed_paths=tuple(changed_paths),
        unchanged_paths=tuple(unchanged_paths),
        missing_paths=tuple(missing_paths),
        ambiguous_path_aliases=_ambiguous_new_path_aliases(current_files.keys(), scope, new_paths),
    )


def _ambiguous_new_path_aliases(
    current_paths: Collection[str], scope: SelectedInputScope, new_paths: list[str]
) -> tuple[tuple[str, str], ...]:
    if scope.base_dir_arg is not None or not new_paths or not current_paths:
        return ()

    new_exact_paths = set(scope.exact_paths).intersection(new_paths)
    aliases: set[tuple[str, str]] = set()
    for item in scope.input_files:
        if item.source_path is None or item.relative_path not in new_exact_paths:
            continue
        source_parts = item.source_path.resolve().parts
        for current_path in current_paths:
            backup_parts = PurePosixPath(current_path).parts
            if source_parts[-len(backup_parts) :] == backup_parts:
                aliases.add((item.relative_path, current_path))
                break
    return tuple(sorted(aliases))


__all__ = [
    "InputScopeDiff",
    "SelectedInputScope",
    "load_selected_scope",
    "summarize_scope_diff",
]
