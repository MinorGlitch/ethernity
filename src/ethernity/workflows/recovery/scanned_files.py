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

"""The payloads of files that were scanned, kept while the same files are read again."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from ethernity.workflows.shared.source_files import source_files_version


@dataclass(frozen=True, slots=True)
class _ScannedFile:
    """The payloads as they were scanned. ``version`` is the one of the file at that time."""

    version: str
    payloads: tuple[bytes, ...] = field(repr=False)


class ScannedFiles:
    """What was scanned from each file, for as long as the file stays the same.

    The payloads can be shares of a key. So whoever makes one also says which files are still in
    use, with ``keep_only``, and calls ``close`` in the end.

    Copies share it: a deep copy is the same object. Then what one of them scans is there for the
    others, and ``close`` ends it for all. Any thread may use it.
    """

    def __init__(self) -> None:
        self._files: dict[Path, _ScannedFile] = {}
        self._closed = False
        self._lock = Lock()

    def __deepcopy__(self, memo: dict[int, Any]) -> ScannedFiles:
        return self

    def payloads_of(self, path: Path, scan: Callable[[], list[bytes]]) -> list[bytes]:
        """Return what is kept of the file, or scan it. Only a scan that went well is kept.

        A file that changes meanwhile is not kept either, as nobody knows what was scanned.
        """

        file = path.absolute()
        before = _version_of(file)
        with self._lock:
            kept = self._files.get(file)
        if kept is not None and kept.version == before:
            return list(kept.payloads)
        self.forget(file)
        payloads = scan()
        if before is not None and _version_of(file) == before:
            self._keep(file, _ScannedFile(before, tuple(payloads)))
        return payloads

    def forget(self, path: Path) -> None:
        """Keep nothing of this file."""

        with self._lock:
            self._files.pop(path.absolute(), None)

    def keep_only(
        self,
        paths: Iterable[Path],
        *,
        among: Collection[Path] | None = None,
        look_at_disk: bool = True,
    ) -> None:
        """Forget all but these files and what is in these folders.

        A file that has changed or is gone is forgotten too. Files that are not in ``among``, when
        it is given, stay as they are. Without ``look_at_disk`` a file that has changed or is gone
        stays too, until ``payloads_of`` is asked for it.
        """

        used = {path.expanduser().absolute() for path in paths}
        with self._lock:
            files = dict(self._files)
        if among is not None:
            files = {file: files[file] for path in among if (file := path.absolute()) in files}
        for file, scanned in files.items():
            if used.isdisjoint((file, *file.parents)) or (
                look_at_disk and _version_of(file) != scanned.version
            ):
                self.forget(file)

    def close(self) -> None:
        """Forget everything, and keep nothing more, also of a scan that has not ended yet."""

        with self._lock:
            self._closed = True
            self._files.clear()

    def _keep(self, file: Path, scanned: _ScannedFile) -> None:
        with self._lock:
            if not self._closed:
                self._files[file] = scanned


def _version_of(file: Path) -> str | None:
    """The version of the file on the disk. None when it can't be told: then nothing is kept.

    ``source_files_version`` has a version for a missing file too, the same one each time.
    """

    try:
        file.stat()
        return source_files_version((file,))
    except OSError:
        return None


__all__ = ["ScannedFiles"]
