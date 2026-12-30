"""Several looks at the same files at once, for ``OpenBackup``, which keeps what they scan."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Condition

from ethernity.core.execution_control import cancellation_point
from ethernity.jobs.shared.recovery.scanned_files import ScannedFiles

# How often a look that waits for another one finds out that it is stopped, in seconds.
_ASK_AGAIN = 0.1


class RunningLooks:
    """The looks that go on now, the oldest first. Each is in a thread of its own.

    Two looks at the same folder would soon be at the same page all the time, and scan each page
    twice. So the older one lets the newer one go first, and takes what that has scanned. The
    newer one never waits: it is what the user asked for last.
    """

    def __init__(self, scans: ScannedFiles) -> None:
        self._scans = scans
        self._looks: list[FileLook] = []
        self._changed = Condition()

    def begin(self) -> FileLook:
        look = FileLook(self._scans, self)
        with self._changed:
            self._looks.append(look)
        return look

    def end(self, look: FileLook) -> None:
        with self._changed:
            self._looks.remove(look)
            self._changed.notify_all()

    def files(self) -> tuple[Path, ...]:
        """All files that a look which still goes on has asked for. It can ask for them again."""

        with self._changed:
            return tuple(file for look in self._looks for file in look.files)

    def go_to(self, look: FileLook, path: Path) -> None:
        """Wait until no newer look is at this file, or right behind this look."""

        with self._changed:
            while self._lets_another_go_first(look, path):
                self._changed.wait(_ASK_AGAIN)
                cancellation_point()
            look.files.add(path)
            look.at, look.is_scanning = path, True
            self._changed.notify_all()

    def has_scanned(self, look: FileLook) -> None:
        with self._changed:
            look.is_scanning = False
            self._changed.notify_all()

    def _lets_another_go_first(self, look: FileLook, path: Path) -> bool:
        if look not in self._looks:
            return False
        newer = self._looks[self._looks.index(look) + 1 :]
        return any(
            other.at in look.files or (other.at == path and other.is_scanning) for other in newer
        )


class FileLook:
    """The scans of the open backup for one look, which notes the files that the look asks for."""

    def __init__(self, scans: ScannedFiles, looks: RunningLooks) -> None:
        self._scans, self._looks = scans, looks
        self.files: set[Path] = set()
        self.at: Path | None = None
        self.is_scanning = False

    def payloads_of(self, path: Path, scan: Callable[[], list[bytes]]) -> list[bytes]:
        self._looks.go_to(self, path)
        try:
            return self._scans.payloads_of(path, scan)
        finally:
            self._looks.has_scanned(self)

    def forget(self, path: Path) -> None:
        self._scans.forget(path)


__all__ = ["FileLook", "RunningLooks"]
