"""Select and measure files without following links."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ethernity.core.bounds import MAX_DECOMPRESSED_PAYLOAD_BYTES, MAX_MANIFEST_FILES
from ethernity.core.execution_control import cancellation_point

MarkState = Literal["yes", "part", "no"]
InputProblem = Literal["too_large", "too_many_files", "missing", "link", "unreadable", "empty"]


@dataclass(frozen=True, slots=True, kw_only=True)
class InputMeasure:
    """How much there is in the files and folders that were measured.

    - ``problem`` is the first reason why a backup would refuse them.
    - ``complete`` is False when a limit was passed. Then the numbers are only what was counted
      until there.
    - ``problem_paths`` are the files and folders that have the problem. Empty when it is a limit
      that all of them pass together.
    """

    files: int
    bytes: int
    problem: InputProblem | None
    complete: bool
    problem_paths: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class ScannedFile:
    """One file, or a path that can't be used."""

    path: Path
    size: int = 0
    problem: InputProblem | None = None


def absolute_path(path: Path) -> Path:
    """Return the full path without looking at the disk, so links in it stay as they are.

    A home folder of somebody who isn't there ("~nobody") is taken for an ordinary name.
    """

    return Path(os.path.abspath(os.path.expanduser(path)))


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


def measure_input(path: Path) -> InputMeasure:
    """Count what a file or folder would add to a backup, without reading any file."""

    return measure_inputs((path,))


def measure_inputs(paths: Iterable[Path]) -> InputMeasure:
    """Count what several files and folders would add together.

    Stops as soon as they pass a limit of one backup, so a huge folder takes no longer than one
    that is a little too big.
    """

    files = size = 0
    refused: dict[InputProblem, list[Path]] = {"missing": [], "link": [], "unreadable": []}
    limit: InputProblem | None = None
    for found in files_in(paths):
        if found.problem is not None:
            refused[found.problem].append(found.path)
            continue
        files += 1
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
        bytes=size,
        problem=problem,
        complete=limit is None,
        problem_paths=tuple(refused.get(problem, ())) if problem is not None else (),
    )


def files_in(paths: Iterable[Path]) -> Iterator[ScannedFile]:
    """Go through files and folders without following links."""

    waiting = [absolute_path(path) for path in paths]
    waiting.reverse()
    while waiting:
        cancellation_point()
        path = waiting.pop()
        found = look_at(path)
        if found is not None:
            yield found
            continue
        try:
            names = sorted(os.listdir(path), reverse=True)
        except OSError:
            yield ScannedFile(path, problem="unreadable")
            continue
        waiting.extend(path / name for name in names)


def look_at(path: Path) -> ScannedFile | None:
    """Tell what a path is. None stands for a folder."""

    try:
        status = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return ScannedFile(path, problem="missing")
    except (OSError, ValueError):
        return ScannedFile(path, problem="unreadable")
    if stat.S_ISLNK(status.st_mode):
        return ScannedFile(path, problem="link")
    if stat.S_ISDIR(status.st_mode):
        return None
    if not stat.S_ISREG(status.st_mode) or not os.access(path, os.R_OK):
        return ScannedFile(path, problem="unreadable")
    return ScannedFile(path, size=status.st_size)
