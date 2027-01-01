"""The rows used to browse, select and compare files on the desk."""

from __future__ import annotations

import os
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ethernity.app.desk.file_scan import (
    InputMeasure,
    InputProblem,
    MarkState,
    look_at,
)
from ethernity.core.bounds import MAX_DECOMPRESSED_PAYLOAD_BYTES
from ethernity.core.execution_control import cancellation_point
from ethernity.jobs.shared.file_summary import absolute_path

FileProblem = InputProblem | Literal["not_folder", "loaded", "not_backup", "not_scan"]
# What a list says beside a file or folder that can't be used.
PROBLEM_WORDS: dict[FileProblem, str] = {
    "too_large": "too big",
    "too_many_files": "too many files",
    "missing": "gone",
    "link": "a link",
    "unreadable": "can't be opened",
    "empty": "empty",
    "not_folder": "not a folder",
    "loaded": "loaded",
    "not_backup": "not a backup",
    "not_scan": "not a scan",
}
_SIZE_UNITS = ("KB", "MB", "GB")
# From here on a backup is large: this many files, or this part of what fits.
MANY_FILES, _MUCH = 20, 1 / 4


@dataclass(frozen=True, slots=True, kw_only=True)
class FileRow:
    """One file or folder, with what is known about it so far.

    None always means that there is nothing to show, never zero: an empty file has a size of 0.

    - ``key`` is the path, which no other row in the list has: the full path on disk, or the path
      stored in a backup. It is never shortened.
    - ``name`` is the last part of the path. It can hold brackets, so show it as plain text.
    - ``folder`` is True for a folder and False for a file.
    - ``size`` is in bytes, for a folder that of all files in it. None until it is measured, and
      when it can't be.
    - ``count`` is how many files a folder holds. None for a file, and for a folder until its files
      are counted.
    - ``marked`` is whether the task takes it. "part" is a folder of which some files are taken.
    - ``share`` is the size against that of the largest marked row, from 0 to 1. None when the row
      gets no bar.
    - ``problem`` identifies why it cannot be used, for example "too_large". None when no
      problem is known.
    """

    key: str
    name: str
    folder: bool
    size: int | None = None
    count: int | None = None
    marked: MarkState = "no"
    share: float | None = None
    problem: FileProblem | None = None

    @property
    def reason(self) -> str:
        return PROBLEM_WORDS[self.problem] if self.problem else ""


@dataclass(frozen=True, slots=True, kw_only=True)
class FolderListing:
    """What is directly inside one folder. ``problem`` says why it can't be listed."""

    rows: tuple[FileRow, ...] = ()
    problem: FileProblem | None = None


def format_size(value: int) -> str:
    """Write a size in a few characters, in thousands: "825 B", "56.8 KB", "352 KB"."""

    if value < 1000:
        return f"{value} B"
    amount = float(value)
    for unit in _SIZE_UNITS:
        amount /= 1000
        if amount < 99.95:
            return f"{amount:.1f} {unit}"
        if amount < 999.5 or unit == _SIZE_UNITS[-1]:
            break
    return f"{amount:.0f} {unit}"


def name_problem(name: str) -> str | None:
    """Tell why a new file or folder can't have this name. None when it can.

    Whether the name is taken, or refused by the disk, is only known when it is made.
    """

    if name in ("", ".", "..") or Path(name).name != name:
        return "Type a name, without a folder in it."
    return None


def list_folder(folder: Path, marked: Collection[Path] = ()) -> FolderListing:
    """List what is directly inside a folder, folders first. Folders are not measured.

    Keep missing marks in the list. The caller applies the current marks when showing the rows.
    """

    folder = absolute_path(folder)
    try:
        paths = [folder / name for name in os.listdir(folder)]
    except (FileNotFoundError, NotADirectoryError):
        gone = not os.path.lexists(folder)
        return FolderListing(problem="missing" if gone else "not_folder")
    except (OSError, ValueError):
        # ValueError is for a path that no disk can have, such as one with a NUL in it.
        return FolderListing(problem="unreadable")
    if marked:
        there = set(paths)
        marks = map(absolute_path, marked)
        paths.extend(mark for mark in marks if mark.parent == folder and mark not in there)
    rows = [_row(path) for path in paths]
    rows.sort(key=lambda row: (not row.folder, row.name.casefold(), row.name))
    return FolderListing(rows=tuple(rows))


def _row(path: Path) -> FileRow:
    cancellation_point()
    found = look_at(path)
    folder = found is None
    size: int | None = None
    problem: InputProblem | None = None
    if found is None:
        # Only a hint: opening the folder is what decides.
        problem = None if os.access(path, os.R_OK | os.X_OK) else "unreadable"
    elif found.problem is not None:
        problem = found.problem
    else:
        size = found.size
        problem = "too_large" if size > MAX_DECOMPRESSED_PAYLOAD_BYTES else None
    return FileRow(
        key=str(path),
        name=path.name,
        folder=folder,
        size=size,
        problem=problem,
    )


def measured_row(row: FileRow, measure: InputMeasure) -> FileRow:
    """Fill in the size and count of a folder once it is measured."""

    return replace(
        row,
        size=measure.bytes if measure.complete else None,
        count=measure.files if measure.complete and row.folder else None,
        problem=measure.problem,
    )


def with_shares(rows: Iterable[FileRow], *, opened: Collection[str] = ()) -> tuple[FileRow, ...]:
    """Compare each marked row with the largest one.

    A folder in ``opened``, given by key, gets no share: the files in it have their own rows.
    """

    rows = tuple(rows)
    sizes = {
        row.key: row.size
        for row in rows
        if row.size is not None and row.marked != "no" and row.key not in opened
    }
    largest = max(sizes.values(), default=0)
    return tuple(
        replace(row, share=sizes[row.key] / largest if largest and row.key in sizes else None)
        for row in rows
    )


def can_be_marked(row: FileRow) -> bool:
    """Whether the mark of a row can be changed.

    A file with a problem can't be marked. One that has its mark can always lose it, and in a
    folder there can be good files beside those with a problem.
    """

    return row.folder or row.problem is None or row.marked != "no"


def is_large_backup(
    measure: InputMeasure | None, *, packed_bytes: int | None, limit_bytes: int
) -> bool:
    """Whether it helps to say how much still fits, and which files are the biggest.

    ``packed_bytes`` is what the files take in the backup, or None while that is not known.
    """

    many = measure is not None and (measure.files > MANY_FILES or not measure.complete)
    return many or (packed_bytes is not None and packed_bytes > limit_bytes * _MUCH)
