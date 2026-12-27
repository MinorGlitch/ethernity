"""Open the dialog that tests what a task saved, and use it the way a person does."""

from __future__ import annotations

import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader, PdfWriter

from ethernity.app.desk import check_dialog
from ethernity.app.desk.check_dialog import CheckDialog, CheckPapers
from ethernity.app.desk.drawing import DrawPage
from ethernity.app.desk.pictures import Document, Pile
from ethernity.app.desk.press import KeyTestPicture, TestFacts
from ethernity.app.desk.scan_picture import ScanFacts, ScanPicture
from ethernity.core.execution_control import cancellation_point
from ethernity.render.types import ShardPosition
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryCheckResult,
)
from ethernity.tasks.run_progress import KeyTest, TellKeyTest
from ethernity.workflows.recovery.session import RecoverySession
from tests.support.desk import wait_for_the_test
from tests.support.desk_dialogs import OpenDialog, open_dialog
from tests.support.press_drawing import pile

_FIXTURES = Path(__file__).parents[1] / "fixtures"
_SMALL = _FIXTURES / "v1_0/golden/base64/sharded_embedded/backup"
# A backup of ten pages, with three sheets.
_CHAIN = _FIXTURES / "v1_2/extension_golden/raw/large_raw_two_extension_chain/chain"
BACKUP, SHEET = _CHAIN / "qr_document.pdf", sorted(_CHAIN.glob("shard-*.pdf"))[0]
OTHER_BACKUP = _SMALL / "qr_document.pdf"
# What the stand-in below says came out of the backup.
CAME_OUT = (("legal/will.pdf", 900), ("keys.kdbx", 800), ("notes.txt", 700))
SAVED = GeneratedRecoveryCheckRequest(documents=(BACKUP, *sorted(_CHAIN.glob("shard-*.pdf"))))


def saved_pdfs(*, sheets: int) -> GeneratedRecoveryCheckRequest:
    """A small backup with some of its sheets."""

    found = sorted(_SMALL.glob("shard-*.pdf"))[:sheets]
    return GeneratedRecoveryCheckRequest(documents=(_SMALL / "qr_document.pdf", *found))


def scan_of(scan: Path, *pages: tuple[Path, int]) -> None:
    """Write what a scanner makes of these pages: each a PDF, and a number that counts from 1."""

    writer = PdfWriter()
    for document, number in pages:
        writer.add_page(PdfReader(document).pages[number - 1])
    writer.write(scan)


def _drawn(document: DocumentPages, /, page: int = 1) -> Document:
    """In the design with which the backup above was made."""

    place = None
    if document.kind == "sheet":
        place = ShardPosition(index=document.number or 1, total=3, threshold=2)
    printed = PrintedDocument(document.kind, "backup", sheet=place, codes=document.codes)
    look = page_sketch("forge", "A4", printed, page, document.pages)
    name = "BACKUP" if place is None else f"SHARD {place.index}"
    return Document(kind=document.kind, name=name, page=look, pages=document.pages)


def _pile_of(document: DocumentPages) -> Pile:
    stand_in = pile(document.kind, document.pages or 1, number=document.number)
    return replace(stand_in, document=_drawn(document))


def papers_of(*sheets: int, draw: DrawPage = _drawn) -> CheckPapers:
    """The papers of the backup above. ``sheets`` are the numbers of those that open it."""

    return CheckPapers(
        draw,
        _pile_of,
        DocumentPages(kind="backup", pages=10),
        tuple(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in sheets),
        needed=2 if sheets else 0,
    )


@contextmanager
def closed(folder: Path) -> Iterator[None]:
    """Nobody can look into the folder, as when the access to a drive is lost."""

    folder.chmod(0)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("nothing is closed to this user")
        yield
    finally:
        folder.chmod(0o700)


class Check:
    """Stands in for the test of all PDFs. It waits for the test case, then passes or fails.

    It tells each of ``sheets`` before it waits, and the rest of the steps when it passes.
    """

    def __init__(self) -> None:
        self.requests: list[GeneratedRecoveryCheckRequest] = []
        self.error: Exception | None = None
        self.sheets: tuple[int, ...] = (1, 2)
        self.answer = threading.Event()
        self.answer.set()
        self.ended = threading.Event()

    @classmethod
    @contextmanager
    def in_place_of_the_real_one(cls) -> Iterator[Check]:
        stand_in = cls()
        with mock.patch.object(check_dialog, "check_generated_recovery", stand_in):
            yield stand_in

    def __call__(
        self,
        request: GeneratedRecoveryCheckRequest,
        *,
        session: RecoverySession | None = None,
        tell: TellKeyTest = lambda _: None,
    ) -> GeneratedRecoveryCheckResult:
        self.requests.append(request)
        for read in range(1, len(self.sheets) + 1):
            tell(KeyTest(self.sheets[:read]))
        try:
            wait_for_the_test(self.answer, "the check of the PDFs")
            cancellation_point()
            if self.error is not None:
                raise self.error
            tell(KeyTest(self.sheets, key_is_back=bool(self.sheets)))
            tell(KeyTest(self.sheets, key_is_back=bool(self.sheets), backup_is_open=True))
            return GeneratedRecoveryCheckResult(3, 2400, len(self.sheets), files=CAME_OUT)
        finally:
            self.ended.set()


class OpenCheck(OpenDialog):
    """The dialog on screen."""

    def sees(self, *words: str) -> bool:
        """Its sentences can take more than one line of the panel."""
        return self.says(*words)

    @property
    def scan_facts(self) -> ScanFacts:
        """What the picture of a scan is made from."""
        return self.host.screen.query_one(ScanPicture).facts

    @property
    def key_facts(self) -> TestFacts:
        """What the picture of the test of all PDFs is made from."""
        return self.host.screen.query_one(KeyTestPicture).facts

    async def test_the_pdfs(self) -> None:
        await self.wait_to_see("All the new PDFs")
        await self.press("down", "enter")

    async def test_a_page(self, scan: str) -> None:
        """Choose the first of the two tests, and type the name of a scan in the folder."""
        await self.wait_to_see("A printed page or a shard")
        await self.press("up", "enter")
        await self.pick(scan)

    async def pick(self, scan: str) -> None:
        await self.wait_to_see("Which scan?", "Type a path")
        await self.press("slash")
        await self.type(scan)
        await self.press("enter")
        await self.wait_until_gone("Which scan?")

    async def type_passphrase(self, words: str) -> None:
        await self.press("enter")
        await self.wait_to_see("The passphrase of this backup")
        await self.type(words)
        await self.press("enter")


@asynccontextmanager
async def open_check(
    make_request: Callable[[], GeneratedRecoveryCheckRequest] = lambda: SAVED,
    papers: CheckPapers | None = None,
    *,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[OpenCheck]:
    """Open the dialog over an empty Home, for the PDFs that ``make_request`` gives.

    ``papers`` are for its pictures.
    """

    async with open_dialog(lambda: CheckDialog(make_request, papers), size=size) as opened:
        dialog = OpenCheck(opened.desk, opened.host)
        dialog.answers = opened.answers
        yield dialog


__all__ = [
    "BACKUP",
    "CAME_OUT",
    "OTHER_BACKUP",
    "SAVED",
    "SHEET",
    "Check",
    "OpenCheck",
    "closed",
    "open_check",
    "papers_of",
    "saved_pdfs",
    "scan_of",
]
