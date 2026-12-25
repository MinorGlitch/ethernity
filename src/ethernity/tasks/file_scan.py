"""Files and folders: listing them, marking them, and measuring what is marked."""

from __future__ import annotations

import os
import stat
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from ethernity.core.bounds import MAX_DECOMPRESSED_PAYLOAD_BYTES, MAX_MANIFEST_FILES
from ethernity.core.execution_control import cancellation_point

MarkState = Literal["yes", "part", "no"]
InputProblem = Literal["too_large", "too_many_files", "missing", "link", "unreadable", "empty"]

# What a list says beside a file or folder that can't be used.
PROBLEM_WORDS: dict[InputProblem, str] = {
    "too_large": "too big",
    "too_many_files": "too many files",
    "missing": "gone",
    "link": "a link",
    "unreadable": "can't be opened",
    "empty": "empty",
}
NOT_A_FOLDER = "not a folder"
_SIZE_UNITS = ("KB", "MB", "GB")
# From here on a backup is large: this many files, or this part of what fits.
_MANY_FILES, _MUCH = 20, 1 / 4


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
    - ``problem`` says in a few words why it can't be used, for example "too big". None when no
      problem is known.
    """

    key: str
    name: str
    folder: bool
    size: int | None = None
    count: int | None = None
    marked: MarkState = "no"
    share: float | None = None
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FolderListing:
    """What is directly inside one folder. ``problem`` says why it can't be listed."""

    rows: tuple[FileRow, ...] = ()
    problem: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class InputMeasure:
    """How much there is in the files and folders that were measured.

    - ``hidden_files`` is how many of ``files`` are hidden and came along with a folder.
    - ``problem`` is the first reason why a backup would refuse them.
    - ``complete`` is False when a limit was passed. Then the numbers are only what was counted
      until there.
    - ``problem_paths`` are the files and folders that have the problem. Empty when it is a limit
      that all of them pass together.
    """

    files: int
    hidden_files: int
    bytes: int
    problem: InputProblem | None
    complete: bool
    problem_paths: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class _Found:
    """One file, or a path that can't be used."""

    path: Path
    size: int = 0
    hidden: bool = False
    problem: InputProblem | None = None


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


def absolute_path(path: Path) -> Path:
    """Return the full path without looking at the disk, so links in it stay as they are.

    A home folder of somebody who isn't there ("~nobody") is taken for an ordinary name.
    """

    return Path(os.path.abspath(os.path.expanduser(path)))


def name_problem(name: str) -> str | None:
    """Tell why a new file or folder can't have this name. None when it can.

    Whether the name is taken, or refused by the disk, is only known when it is made.
    """

    if name in ("", ".", "..") or Path(name).name != name:
        return "Type a name, without a folder in it."
    return None


class MarkLookup:
    """Tells for any number of paths whether they are marked, without going through all marks.

    Make a new one when the marks change. A list or tree can then ask for each row on its own.
    """

    def __init__(self, marked: Iterable[Path]) -> None:
        self._marks = frozenset(map(absolute_path, marked))
        around: set[Path] = set()
        for mark in self._marks:
            for folder in mark.parents:
                if folder in around:
                    break
                around.add(folder)
        self._around = frozenset(around)

    def state(self, path: Path) -> MarkState:
        """Tell whether a file or folder is marked, itself or with a folder around it."""

        path = absolute_path(path)
        if path in self._marks or not self._marks.isdisjoint(path.parents):
            return "yes"
        return "part" if path in self._around else "no"


def mark_state(path: Path, marked: Iterable[Path]) -> MarkState:
    """Tell it for one path. Use ``MarkLookup`` for more than one."""

    return MarkLookup(marked).state(path)


def add_mark(marked: Iterable[Path], path: Path) -> tuple[Path, ...]:
    """Mark a file or folder. A folder takes over the marks inside it."""

    path = absolute_path(path)
    marks = tuple(map(absolute_path, marked))
    if any(path.is_relative_to(mark) for mark in marks):
        return marks
    return (*(mark for mark in marks if not mark.is_relative_to(path)), path)


def remove_mark(marked: Iterable[Path], path: Path) -> tuple[Path, ...]:
    """Take the mark off a file or folder and off everything inside it.

    A marked folder around it is replaced by whatever else is in that folder, hidden files too.
    Raises OSError when that folder can't be listed, and ValueError when no disk can have it.
    """

    path = absolute_path(path)
    marks: list[Path] = []
    for mark in map(absolute_path, marked):
        if mark.is_relative_to(path):
            continue
        if path.is_relative_to(mark):
            marks.extend(_everything_else(mark, path))
        else:
            marks.append(mark)
    return tuple(marks)


def _everything_else(folder: Path, path: Path) -> Iterator[Path]:
    """Go down from a folder to a path inside it, naming all that lies beside the way."""

    for step in path.relative_to(folder).parts:
        way = folder / step
        yield from (folder / name for name in sorted(os.listdir(folder)) if folder / name != way)
        folder = way


def list_folder(folder: Path, marked: Collection[Path] = ()) -> FolderListing:
    """List what is directly inside a folder, folders first. Folders are not measured.

    A marked file that is not there any more keeps its row and says that it is gone.
    """

    folder = absolute_path(folder)
    try:
        paths = [folder / name for name in os.listdir(folder)]
    except (FileNotFoundError, NotADirectoryError):
        gone = not os.path.lexists(folder)
        return FolderListing(problem=PROBLEM_WORDS["missing"] if gone else NOT_A_FOLDER)
    except (OSError, ValueError):
        # ValueError is for a path that no disk can have, such as one with a NUL in it.
        return FolderListing(problem=PROBLEM_WORDS["unreadable"])
    marks = tuple(map(absolute_path, marked))
    there = set(paths)
    paths.extend(mark for mark in marks if mark.parent == folder and mark not in there)
    lookup = MarkLookup(marks)
    rows = [replace(_row(path), marked=lookup.state(path)) for path in paths]
    rows.sort(key=lambda row: (not row.folder, row.name.casefold(), row.name))
    return FolderListing(rows=tuple(rows))


def _row(path: Path) -> FileRow:
    cancellation_point()
    found = _look_at(path)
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
        problem=None if problem is None else PROBLEM_WORDS[problem],
    )


def measure_input(path: Path) -> InputMeasure:
    """Count what a file or folder would add to a backup, without reading any file."""

    return measure_inputs((path,))


def measure_inputs(paths: Iterable[Path]) -> InputMeasure:
    """Count what several files and folders would add together.

    Stops as soon as they pass a limit of one backup, so a huge folder takes no longer than one
    that is a little too big.
    """

    files = hidden_files = size = 0
    refused: dict[InputProblem, list[Path]] = {"missing": [], "link": [], "unreadable": []}
    limit: InputProblem | None = None
    for found in _files_in(paths):
        if found.problem is not None:
            refused[found.problem].append(found.path)
            continue
        files += 1
        hidden_files += found.hidden
        size += found.size
        if files > MAX_MANIFEST_FILES:
            limit = "too_many_files"
        elif size > MAX_DECOMPRESSED_PAYLOAD_BYTES:
            limit = "too_large"
        if limit is not None:
            break
    problem = limit or next((name for name, where in refused.items() if where), None)
    if problem is None and files == 0:
        problem = "empty"
    return InputMeasure(
        files=files,
        hidden_files=hidden_files,
        bytes=size,
        problem=problem,
        complete=limit is None,
        problem_paths=tuple(refused.get(problem, ())) if problem is not None else (),
    )


def measured_row(row: FileRow, measure: InputMeasure) -> FileRow:
    """Fill in the size and count of a folder once it is measured."""

    return replace(
        row,
        size=measure.bytes if measure.complete else None,
        count=measure.files if measure.complete and row.folder else None,
        problem=None if measure.problem is None else PROBLEM_WORDS[measure.problem],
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

    many = measure is not None and (measure.files > _MANY_FILES or not measure.complete)
    return many or (packed_bytes is not None and packed_bytes > limit_bytes * _MUCH)


def biggest_files(paths: Iterable[Path]) -> tuple[FileRow, ...]:
    """List every file in the marked paths, the largest first.

    Looks at no more files than one backup can hold.
    """

    rows: list[FileRow] = []
    for found in _files_in(paths):
        if found.problem is not None:
            continue
        rows.append(
            FileRow(
                key=str(found.path),
                name=found.path.name,
                folder=False,
                size=found.size,
                marked="yes",
            )
        )
        if len(rows) == MAX_MANIFEST_FILES:
            break
    rows.sort(key=lambda row: (-(row.size or 0), row.key))
    return with_shares(rows)


def rows_by_top_folder(files: Iterable[tuple[str, int]]) -> tuple[FileRow, ...]:
    """Group stored files, given as path and size, into one row per top folder."""

    rows: dict[str, FileRow] = {}
    for path, size in files:
        name, slash, _ = path.partition("/")
        row = rows.get(name) or FileRow(key=name, name=name, folder=bool(slash), size=0)
        rows[name] = replace(
            row,
            size=(row.size or 0) + size,
            count=(row.count or 0) + 1 if row.folder else None,
        )
    return tuple(rows.values())


def _files_in(paths: Iterable[Path]) -> Iterator[_Found]:
    """Go through files and folders without following links."""

    waiting = [(absolute_path(path), False) for path in paths]
    waiting.reverse()
    while waiting:
        cancellation_point()
        path, hidden = waiting.pop()
        found = _look_at(path)
        if found is not None:
            yield replace(found, hidden=hidden)
            continue
        try:
            names = sorted(os.listdir(path), reverse=True)
        except OSError:
            yield _Found(path, problem="unreadable")
            continue
        waiting.extend((path / name, hidden or name.startswith(".")) for name in names)


def _look_at(path: Path) -> _Found | None:
    """Tell what a path is. None stands for a folder."""

    try:
        status = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return _Found(path, problem="missing")
    except (OSError, ValueError):
        return _Found(path, problem="unreadable")
    if stat.S_ISLNK(status.st_mode):
        return _Found(path, problem="link")
    if stat.S_ISDIR(status.st_mode):
        return None
    if not stat.S_ISREG(status.st_mode) or not os.access(path, os.R_OK):
        return _Found(path, problem="unreadable")
    return _Found(path, size=status.st_size)


__all__ = [
    "NOT_A_FOLDER",
    "PROBLEM_WORDS",
    "FileRow",
    "FolderListing",
    "InputMeasure",
    "InputProblem",
    "MarkLookup",
    "MarkState",
    "absolute_path",
    "add_mark",
    "biggest_files",
    "can_be_marked",
    "format_size",
    "is_large_backup",
    "list_folder",
    "mark_state",
    "measure_input",
    "measure_inputs",
    "measured_row",
    "name_problem",
    "remove_mark",
    "rows_by_top_folder",
    "with_shares",
]
