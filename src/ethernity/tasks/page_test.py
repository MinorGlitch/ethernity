"""Test one scanned page or sheet: what it is, whether it is of this backup, and what reads.

The codes on a page say which document they are of and which part of it they hold. Only the saved
PDF knows how many codes stand on which page, so a code that does not read is noticed there.
"""

from __future__ import annotations

import filecmp
import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.sharding import (
    KEY_TYPE_SIGNING_SEED,
    decode_shard_payload,
    verify_shard_payload,
)
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType
from ethernity.qr.scan import NoQrPayloadsError, QrScanError, scan_qr_payloads_with_sources
from ethernity.tasks.endings import StoryText
from ethernity.tasks.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.workflows.recovery.frame_inputs import frame_from_scanned_payload

# A scan can have hundreds of pages. Those that need attention come first, and get the room.
_MOST_LINES = 8

_DAMAGED = "Damaged sheet"
_ANOTHER_ID = (
    "The new PDFs have another ID. "
    "Paper like this comes from an earlier backup, or from another one."
)
_SCAN_AGAIN = (
    "Scan it again, flat and sharp. If that doesn't help, print the page once more at 100% size."
)


@dataclass(frozen=True, slots=True)
class PageTest:
    """What a scan holds, in words. ``pages`` has a line for each page or sheet in it.

    ``passed`` is True when there is a page, every one is of this backup, and no code of them is
    known to be missing.
    """

    passed: bool
    title: str
    detail: str
    pages: tuple[StoryText, ...] = ()


@dataclass(frozen=True, slots=True)
class _Found:
    """A page or a sheet in the scan. ``ours`` is False when it is not of the saved PDFs."""

    line: StoryText
    is_sheet: bool = False
    ours: bool = True

    @property
    def good(self) -> bool:
        return self.line.state == "done"


class _NothingToCompare(Exception):
    """The saved PDFs can't be read any more."""


def check_page(path: Path, request: GeneratedRecoveryCheckRequest) -> PageTest:
    """Read the codes of one scan and compare them with the PDFs that ``request`` names."""

    if path.resolve() in {saved.resolve() for saved in request.documents}:
        return _NOT_A_SCAN
    if not os.access(path, os.R_OK):
        return _NOT_OPENED
    if any(_is_copy(path, saved) for saved in request.documents):
        return _A_COPY
    try:
        payloads = [scanned.data for scanned in scan_qr_payloads_with_sources([path])]
    except NoQrPayloadsError:
        return _NO_CODES
    except QrScanError:
        return _NOT_READ
    cancellation_point()
    frames = [frame for payload in payloads if (frame := _frame(payload)) is not None]
    if not frames:
        return _NOT_OF_A_BACKUP
    try:
        found = tuple(_Saved(request).find(frames))
    except _NothingToCompare:
        return _NOTHING_TO_COMPARE
    return _told(found)


_NOT_A_SCAN = PageTest(
    False,
    "This is one of the new PDFs",
    "Print a page of it, scan that, and choose the scan.",
)
_A_COPY = PageTest(
    False,
    "This is a copy of a new PDF",
    "It says nothing about the paper. Print a page of it, scan that, and choose the scan.",
)
# For an error that nobody expects.
PAGE_NOT_TESTED = PageTest(
    False, "The page can't be tested", "Something went wrong that is no fault of the page."
)
_NO_CODES = PageTest(
    False,
    "No codes found",
    "The recovery guide and the inventory have none: test a backup page or a sheet. "
    "If this is one, scan it again, flat and sharp.",
)
_NOT_OPENED = PageTest(
    False,
    "This file can't be opened",
    "It is gone, or you have no access to it. Is the drive still connected?",
)
_NOT_READ = PageTest(
    False,
    "This file can't be read",
    "Choose a PDF or a picture, such as PNG or JPG. If it is one, scan the page again.",
)
_NOT_OF_A_BACKUP = PageTest(
    False,
    "These codes are not of a backup",
    "Test a backup page or a sheet. The recovery kit can't be tested here: open it in a browser.",
)
_NOTHING_TO_COMPARE = PageTest(
    False,
    "The page can't be compared",
    "The new PDFs can't be read any more. Is the drive still connected?",
)


def _is_copy(path: Path, saved: Path) -> bool:
    """Whether a file has the same content as a saved PDF. No scan of paper has that."""

    try:
        return filecmp.cmp(path, saved, shallow=False)
    except OSError:
        # Whether the saved PDFs are still there comes up when the page is compared with them.
        return False


def _frame(payload: bytes) -> Frame | None:
    """What a code holds, or None when it is not one of Ethernity's."""

    try:
        return frame_from_scanned_payload(payload)
    except ValueError:
        return None


class _Saved:
    """The PDFs that the task saved. The backup comes first, then its sheets."""

    def __init__(self, request: GeneratedRecoveryCheckRequest) -> None:
        self._backup, *self._sheets = request.documents
        # Only an update needs the backup from before.
        self._name = "Backup" if request.base_request is None else "Update"
        head = request.expected_head_doc_hash
        self._id = None if head is None else bytes.fromhex(head)[:DOC_ID_LEN]

    def find(self, frames: Iterable[Frame]) -> Iterator[_Found]:
        """Tell the pages and sheets of a scan apart. A code that was read twice counts once."""

        different = set(frames)
        sheets = {frame for frame in different if frame.frame_type == FrameType.KEY_DOCUMENT}
        codes = different - sheets
        for doc_id in sorted({frame.doc_id for frame in codes}):
            if self._is_of_backup(doc_id):
                yield from self._pages([frame for frame in codes if frame.doc_id == doc_id])
            else:
                yield _Found(_other_id("Backup page", doc_id), ours=False)
        for name, doc_id in sorted((_sheet_name(sheet), sheet.doc_id) for sheet in sheets):
            if name == _DAMAGED:
                line = StoryText(name, "What its code holds was changed", "failed")
                yield _Found(line, is_sheet=True)
            elif self._is_of_sheets(doc_id):
                yield _Found(StoryText(name, "Its code reads", "done"), is_sheet=True)
            else:
                yield _Found(_other_id(name, doc_id), is_sheet=True, ours=False)

    def _is_of_backup(self, doc_id: bytes) -> bool:
        return doc_id == self._id if self._id is not None else doc_id in _ids(self._backup)

    def _is_of_sheets(self, doc_id: bytes) -> bool:
        """The sheets of an update open the first backup, and have the ID of that one."""

        return doc_id == self._id or doc_id in _ids(*self._sheets[:1])

    def _pages(self, codes: Sequence[Frame]) -> Iterator[_Found]:
        """The pages that these codes stand on. The signature is the last code of all."""

        parts = [frame for frame in codes if frame.frame_type == FrameType.MAIN_DOCUMENT]
        on_pages = _codes_on_pages(self._backup, parts[0].total if parts else None)
        places = {frame.index for frame in parts}
        if len(parts) < len(codes):
            places.add(sum(on_pages) - 1)
        for number, end in enumerate(accumulate(on_pages), 1):
            count = on_pages[number - 1]
            read = len(places.intersection(range(end - count, end)))
            if read:
                name = f"{self._name}, page {number} of {len(on_pages)}"
                yield _Found(_codes_line(name, read, count))


def _codes_on_pages(backup: Path, parts: int | None) -> tuple[int, ...]:
    """How many codes stand on each page of the saved PDF, where every code is one picture.

    ``parts`` is how many codes the backup has, when that is known. A signature is one more.
    """

    try:
        counts = tuple(len(page.images) for page in PdfReader(backup).pages)
    except (OSError, ValueError, PdfReadError) as error:
        raise _NothingToCompare from error
    if not any(counts) or (parts is not None and sum(counts) not in (parts, parts + 1)):
        raise _NothingToCompare
    return counts


def _ids(*pdfs: Path) -> set[bytes]:
    try:
        scanned = scan_qr_payloads_with_sources(pdfs) if pdfs else ()
    except (OSError, QrScanError) as error:
        raise _NothingToCompare from error
    return {frame.doc_id for code in scanned if (frame := _frame(code.data)) is not None}


def _sheet_name(sheet: Frame) -> str:
    """Which sheet it is. ``_DAMAGED`` when what it holds isn't whole or was changed."""

    try:
        payload = decode_shard_payload(sheet.data)
    except ValueError:
        return _DAMAGED
    if payload.doc_hash[:DOC_ID_LEN] != sheet.doc_id or not verify_shard_payload(payload):
        return _DAMAGED
    name = "Signing-key sheet" if payload.key_type == KEY_TYPE_SIGNING_SEED else "Recovery sheet"
    return f"{name} {payload.share_index} of {payload.share_count}"


def _other_id(name: str, doc_id: bytes) -> StoryText:
    return StoryText(name, f"Its ID is {doc_id.hex()}", "failed")


def _codes_line(name: str, read: int, count: int) -> StoryText:
    if read < count:
        return StoryText(name, f"{read} of {count} codes read", "failed")
    return StoryText(name, "Its code reads" if count == 1 else f"All {count} codes read", "done")


# The words for all of it


def _told(found: tuple[_Found, ...]) -> PageTest:
    bad = [page for page in found if not page.good]
    lines = _lines([*bad, *(page for page in found if page.good)])
    what = "sheet" if found[0].is_sheet else "page"
    if any(not page.ours for page in bad):
        title = (
            f"This {what} is not of the new PDFs"
            if len(found) == 1
            else "Not all of this is of the new PDFs"
        )
        return PageTest(False, title, _ANOTHER_ID, lines)
    if len(found) == 1:
        good, bad_title = f"This {what} is good", f"This {what} is not good yet"
        belongs = "It belongs to this backup."
    else:
        good, bad_title = f"All {len(found)} are good", f"{len(bad)} of {len(found)} not good yet"
        belongs = "They belong to this backup."
    if bad:
        return PageTest(False, bad_title, _SCAN_AGAIN, lines)
    return PageTest(True, good, belongs, lines)


def _lines(pages: list[_Found]) -> tuple[StoryText, ...]:
    """A line for each page, and one for the rest when there are too many."""

    if len(pages) <= _MOST_LINES:
        return tuple(page.line for page in pages)
    shown, rest = pages[: _MOST_LINES - 1], pages[_MOST_LINES - 1 :]
    bad = sum(not page.good for page in rest)
    words = f"{bad} of them not good yet" if bad else "All their codes read"
    more = StoryText(f"{len(rest)} more pages", words, "failed" if bad else "done")
    return (*(page.line for page in shown), more)


__all__ = ["PAGE_NOT_TESTED", "PageTest", "check_page"]
