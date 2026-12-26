"""Count how often each file is scanned for codes, and write files with several codes."""

from __future__ import annotations

import io
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest
from PIL import Image

from ethernity.qr import scan as qr_scan
from ethernity.qr.codec import qr_bytes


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


__all__ = ["CountedScans", "count_scans", "write_pdf", "write_picture"]
