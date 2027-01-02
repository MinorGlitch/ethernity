"""Test one scanned page or sheet: what it is, whether it is of this backup, and what reads.

The codes on a page say which document they are of and which part of it they hold. Only the saved
PDF knows how many codes stand on which page, so a code that does not read is noticed there.
"""

from __future__ import annotations

import filecmp
import os
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import accumulate
from pathlib import Path
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ethernity.app.desk.execution.endings import StoryText
from ethernity.app.desk.execution.recovery_check import GeneratedRecoveryCheckRequest
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.sharding import (
    KEY_TYPE_SIGNING_SEED,
    decode_shard_payload,
    verify_shard_payload,
)
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType
from ethernity.jobs.shared.recovery.frame_inputs import frame_from_scanned_payload
from ethernity.qr.scan import NoQrPayloadsError, QrScanError, scan_qr_payloads_with_sources

# A scan can have hundreds of pages. Those that need attention come first, and get the room.
_MOST_LINES = 8

_ANOTHER_ID = (
    "The new PDFs have another ID. "
    "Paper like this comes from an earlier backup, or from another one."
)
_SCAN_AGAIN = (
    "Scan it again, flat and sharp. If that doesn't help, print the page once more at 100% size."
)


@dataclass(frozen=True, slots=True)
class TestedPaper:
    """One page or sheet in the scan, and which of its codes were read.

    ``number`` of ``total`` is the page in its PDF, or the sheet among the sheets. Both are None
    when that is not known, as with a page of another backup. All codes that a scan has of one
    other backup are one paper, because they don't say on which pages they stood. ``read`` has the
    places of the codes that were read, from 0 in the order in which they are printed, out of
    ``codes``. The whole PDF has ``codes_in_all``.
    """

    kind: Literal["backup", "sheet", "signing_sheet"]
    number: int | None = None
    total: int | None = None
    codes: int = 1
    read: frozenset[int] = frozenset()
    fault: Literal["another", "damaged"] | None = None
    codes_in_all: int | None = None

    @property
    def good(self) -> bool:
        return self.fault is None and len(self.read) == self.codes


@dataclass(frozen=True, slots=True)
class PageTest:
    """What a scan holds, in words. ``pages`` has a line for each page or sheet that needs one.

    ``papers`` has all of them one by one: the backup in its order, then its sheets, then the
    papers of other backups.

    ``passed`` is True when there is a page, every one is of this backup, and no code of them is
    known to be missing.
    """

    passed: bool
    title: str
    detail: str
    pages: tuple[StoryText, ...] = ()
    papers: tuple[TestedPaper, ...] = ()


@dataclass(frozen=True, slots=True)
class _Found:
    """A page or a sheet in the scan, and the words for it."""

    line: StoryText
    paper: TestedPaper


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
    told = _told(found)
    without = _pages_of(path) - len(found)
    if without < 1 or any(page.paper.fault == "another" for page in found):
        # All codes of another backup are one paper, however many pages they are on.
        return told
    return replace(told, detail=f"{told.detail} {_not_told(without)}")


def _pages_of(scan: Path) -> int:
    """How many pages a scan has. A picture has one, and one that can't be counted has none."""

    if scan.suffix.lower() != ".pdf":
        return 1
    try:
        return len(PdfReader(scan).pages)
    except (OSError, ValueError, PdfReadError):
        return 0


def _not_told(pages: int) -> str:
    """The backs of pages are blank, so this is no fault. But a page can be among them."""

    if pages == 1:
        return "One more page of the scan has no code that could be read, or is there twice."
    return f"{pages} more pages of the scan have no code that could be read, or are there twice."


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
    "The recovery guide and the inventory have none: test a backup page or a shard. "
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
    "Test a backup page or a shard. The recovery kit can't be tested here: open it in a browser.",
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
        self._name = "Update" if request.base_inputs.has_source else "Backup"
        head = request.expected_head_doc_hash
        self._id = None if head is None else bytes.fromhex(head)[:DOC_ID_LEN]

    def find(self, frames: Iterable[Frame]) -> Iterator[_Found]:
        """Tell the pages and sheets of a scan apart. A code that was read twice counts once.

        Those of this backup come first: its pages, its sheets, and those that are damaged. Then
        come the ones of another backup.
        """

        yield from sorted(self._find(frames), key=lambda found: _RANKS[found.paper.fault])

    def _find(self, frames: Iterable[Frame]) -> Iterator[_Found]:
        different = set(frames)
        sheets = {frame for frame in different if frame.frame_type == FrameType.KEY_DOCUMENT}
        codes = different - sheets
        for doc_id in sorted({frame.doc_id for frame in codes}):
            of_document = [frame for frame in codes if frame.doc_id == doc_id]
            if self._is_of_backup(doc_id):
                yield from self._pages(of_document)
            else:
                yield _other_page(doc_id, codes=len(of_document))
        papers = {sheet: _sheet_paper(sheet) for sheet in sheets}
        for sheet in sorted(sheets, key=lambda sheet: (_place(papers[sheet]), sheet.doc_id)):
            yield self._sheet(papers[sheet], sheet.doc_id)

    def _sheet(self, paper: TestedPaper, doc_id: bytes) -> _Found:
        if paper.fault == "damaged":
            return _Found(
                StoryText("Damaged shard", "What its code holds was changed", "failed"), paper
            )
        name = _sheet_name(paper)
        if self._is_of_sheets(doc_id):
            return _Found(StoryText(name, "Its code reads", "done"), paper)
        return _Found(_other_id(name, doc_id), replace(paper, fault="another"))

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
            start = end - count
            read = frozenset(place - start for place in places.intersection(range(start, end)))
            if read:
                name = f"{self._name}, page {number} of {len(on_pages)}"
                paper = TestedPaper(
                    "backup", number, len(on_pages), count, read, codes_in_all=sum(on_pages)
                )
                yield _Found(_codes_line(name, len(read), count), paper)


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


def _sheet_paper(sheet: Frame) -> TestedPaper:
    """Which sheet it is. A damaged one when what it holds isn't whole or was changed."""

    damaged = TestedPaper("sheet", fault="damaged")
    try:
        payload = decode_shard_payload(sheet.data)
    except ValueError:
        return damaged
    if payload.doc_hash[:DOC_ID_LEN] != sheet.doc_id or not verify_shard_payload(payload):
        return damaged
    return TestedPaper(
        "signing_sheet" if payload.key_type == KEY_TYPE_SIGNING_SEED else "sheet",
        payload.share_index,
        payload.share_count,
        read=frozenset((0,)),
    )


def _sheet_name(paper: TestedPaper) -> str:
    name = "Signing-key shard" if paper.kind == "signing_sheet" else "Shard"
    return f"{name} {paper.number} of {paper.total}"


_RANKS = {None: 0, "damaged": 1, "another": 2}


def _place(sheet: TestedPaper) -> tuple[bool, str, int]:
    """Recovery sheets come first and those for the signing key next, by number. Damaged last."""

    return sheet.number is None, sheet.kind, sheet.number or 0


def _other_page(doc_id: bytes, *, codes: int) -> _Found:
    paper = TestedPaper("backup", codes=codes, read=frozenset(range(codes)), fault="another")
    return _Found(_other_id("Backup page", doc_id), paper)


def _other_id(name: str, doc_id: bytes) -> StoryText:
    return StoryText(name, f"Its ID is {doc_id.hex()}", "failed")


def _codes_line(name: str, read: int, count: int) -> StoryText:
    if read < count:
        return StoryText(name, f"{read} of {count} codes read", "failed")
    return StoryText(name, "Its code reads" if count == 1 else f"All {count} codes read", "done")


# The words for all of it


def _told(found: tuple[_Found, ...]) -> PageTest:
    papers = tuple(page.paper for page in found)
    bad = sum(not paper.good for paper in papers)
    lines = _lines(found)
    what = "page" if papers[0].kind == "backup" else "shard"
    if any(paper.fault == "another" for paper in papers):
        title = (
            f"This {what} is not of the new PDFs"
            if len(papers) == 1
            else "Not all of this is of the new PDFs"
        )
        return PageTest(False, title, _ANOTHER_ID, lines, papers)
    if len(papers) == 1:
        good, bad_title = f"This {what} is good", f"This {what} is not good yet"
        belongs = "It belongs to this backup."
    else:
        good, bad_title = f"All {len(papers)} are good", f"{bad} of {len(papers)} not good yet"
        belongs = "They belong to this backup."
    if bad:
        return PageTest(False, bad_title, _SCAN_AGAIN, lines, papers)
    return PageTest(True, good, belongs, lines, papers)


def _lines(found: Sequence[_Found]) -> tuple[StoryText, ...]:
    """The pages that need attention, and one line for all the others.

    When all are good, each is named as long as there is room.
    """

    good = [page.line for page in found if page.paper.good]
    bad = [page.line for page in found if not page.paper.good]
    if not bad:
        return _shortened(good, _MOST_LINES, "All their codes read", "done")
    if not good:
        return _shortened(bad, _MOST_LINES, "Not good yet", "failed")
    others = "1 other is good" if len(good) == 1 else f"{len(good)} others are good"
    return (
        *_shortened(bad, _MOST_LINES - 1, "Not good yet", "failed"),
        StoryText(others, "All codes read", "done"),
    )


def _shortened(
    lines: Sequence[StoryText], most: int, words: str, state: Literal["done", "failed"]
) -> tuple[StoryText, ...]:
    """The first lines, and one with ``words`` for the rest when there are too many."""

    if len(lines) <= most:
        return tuple(lines)
    rest = StoryText(f"{len(lines) - most + 1} more pages", words, state)
    return (*lines[: most - 1], rest)


__all__ = ["PAGE_NOT_TESTED", "PageTest", "TestedPaper", "check_page"]
