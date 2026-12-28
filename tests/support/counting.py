"""Count the slow work: files scanned for codes, files read, backups packed and keys derived.

Each is counted in the core, where all callers meet, and the real work is still done. So a test
does not depend on which function of ``tasks`` asks for it.
"""

from __future__ import annotations

import asyncio
import gc
import io
import os
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import pytest
from PIL import Image

from ethernity.crypto import age_runtime
from ethernity.formats import document_codec
from ethernity.qr import scan as qr_scan
from ethernity.qr.codec import qr_bytes
from ethernity.workflows.shared import file_inputs
from tests.support.desk_dialogs import OpenDialog


class CountedScans:
    """The files that were really scanned, in order. A file that was not opened is not in here.

    It stands in for the process in which one file is scanned, the last step of a scan. Whatever
    decides that a file need not be scanned comes before that. The codes are read here, from the
    real file, because a process for each would only make the tests slower.
    """

    def __init__(self) -> None:
        self.files: list[Path] = []
        self._after: dict[Path, Callable[[], object]] = {}

    def __call__(self, path: Path, *, wall_seconds: float) -> list[bytes]:
        del wall_seconds
        self.files.append(path)
        try:
            return qr_scan._scan_one_path(path, qr_scan._load_decoder())
        finally:
            self._after.pop(path, lambda: None)()

    @property
    def counts(self) -> dict[str, int]:
        """How often each file was scanned, by its name."""

        return dict(Counter(path.name for path in self.files))

    def after_the_next(self, path: Path, act: Callable[[], object]) -> None:
        """Do this once, when the codes of the file were read and before they are handed on."""

        self._after[path] = act


def count_scans(monkeypatch: pytest.MonkeyPatch) -> CountedScans:
    """Count every scan of a file until the test ends."""

    scans = CountedScans()
    monkeypatch.setattr(qr_scan, "_scan_one_path_disposable", scans)
    return scans


def write_picture(path: Path, *codes: bytes | str) -> Path:
    """Write one picture with these codes beside each other. Without any it is blank."""

    path.parent.mkdir(parents=True, exist_ok=True)
    pictures = [_picture(code) for code in codes]
    size = (
        sum(one.width for one in pictures) or 90,
        max((one.height for one in pictures), default=90),
    )
    whole = Image.new("L", size, "white")
    left = 0
    for picture in pictures:
        whole.paste(picture, (left, 0))
        left += picture.width
    whole.save(path)
    return path


def write_pdf(path: Path, codes: Iterable[bytes | str]) -> Path:
    """Write a PDF with one code on each page."""

    path.parent.mkdir(parents=True, exist_ok=True)
    first, *others = [_picture(code) for code in codes]
    first.save(path, save_all=True, append_images=others)
    return path


def _picture(code: bytes | str) -> Image.Image:
    return Image.open(io.BytesIO(qr_bytes(code, scale=4))).convert("L")


_Kind = TypeVar("_Kind")
# A usual time, in seconds. It takes 8 bytes.
_MADE_AT = 1_800_000_001


class Contents(bytes):
    """What was read of a file, for a test that looks for it later."""

    read_by: CountedWork


@dataclass(frozen=True)
class Work:
    """How often each was done. ``reads`` has the files by their name."""

    reads: dict[str, int] = field(default_factory=dict)
    packs: int = 0
    keys: int = 0


class CountedWork:
    """The work that was done since the last ``take``."""

    def __init__(self) -> None:
        self._reads: list[Path] = []
        self._packs: list[None] = []
        self._keys: list[None] = []
        self._after: dict[Path, Callable[[], object]] = {}

    def take(self) -> Work:
        """What was done since this was asked the last time."""

        reads = dict(Counter(path.name for path in self._reads))
        work = Work(reads, len(self._packs), len(self._keys))
        for done in (self._reads, self._packs, self._keys):
            done.clear()
        return work

    def after_the_next_read(self, path: Path, act: Callable[[], object]) -> None:
        """Do this once, when the file was read and before its contents are handed on."""

        self._after[path] = act

    @property
    def contents_held(self) -> int:
        """Of how many files somebody still has the contents that were read."""

        return sum(contents.read_by is self for contents in still_there(Contents))

    def note_reads(self, read: Callable[[Any], bytes]) -> Callable[[Any], bytes]:
        def noted(planned: Any) -> bytes:
            path = Path(planned.source_path)
            self._reads.append(path)
            contents = Contents(read(planned))
            contents.read_by = self
            self._after.pop(path, lambda: None)()
            return contents

        return noted

    def note_packs(self, pack: Callable[..., Any]) -> Callable[..., Any]:
        """Count the packs, all at one time of day.

        The time takes 4 bytes less in one second of 128. Without this, two counts of the same
        files would now and then not find the same size.
        """

        def at_one_time(*args: Any, **options: Any) -> Any:
            if options.get("created_at") is None:
                options["created_at"] = _MADE_AT
            return pack(*args, **options)

        return _noted(at_one_time, self._packs)

    def note_keys(self, use_key: Callable[..., Any]) -> Callable[..., Any]:
        return _noted(use_key, self._keys)


def _noted(work: Callable[..., Any], done: list[None]) -> Callable[..., Any]:
    def noted(*args: Any, **options: Any) -> Any:
        done.append(None)
        return work(*args, **options)

    return noted


def count_work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    """Count until the test ends. An encryption is one key, also when age has to try again."""

    work = CountedWork()
    read = work.note_reads(file_inputs._read_planned_input_file)
    monkeypatch.setattr(file_inputs, "_read_planned_input_file", read)
    pack = work.note_packs(document_codec.build_manifest_and_payload)
    monkeypatch.setattr(document_codec, "build_manifest_and_payload", pack)
    for name in ("_encrypt_with_pyrage", "_decrypt_with_pyrage"):
        monkeypatch.setattr(age_runtime, name, work.note_keys(getattr(age_runtime, name)))
    return work


def still_there(kind: type[_Kind]) -> list[_Kind]:
    """All objects of a class that somebody holds, those of an earlier test too."""

    gc.collect()
    return [one for one in gc.get_objects() if type(one) is kind]


def edit_in_place(path: Path, data: bytes) -> None:
    """Write other contents of the same length, and put the time of the last change back."""

    before = path.stat()
    assert len(data) == before.st_size
    with path.open("r+b") as file:
        file.write(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size,
        before.st_mtime_ns,
        before.st_ino,
    )


async def on_the_ui(opened: OpenDialog, act: Callable[[], object]) -> None:
    """Do this as the app would, and wait until it is done."""

    done = asyncio.Event()

    def then_tell() -> None:
        act()
        done.set()

    opened.host.call_later(then_tell)
    await opened.desk.until(done.is_set, "the change")


__all__ = [
    "CountedScans",
    "CountedWork",
    "Work",
    "count_scans",
    "count_work",
    "edit_in_place",
    "on_the_ui",
    "still_there",
    "write_pdf",
    "write_picture",
]
