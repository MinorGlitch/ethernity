"""Open the dialog that tests what a task saved, and use it the way a person does."""

from __future__ import annotations

import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader, PdfWriter

from ethernity.app.desk import check_dialog
from ethernity.app.desk.check_dialog import CheckDialog
from ethernity.core.execution_control import cancellation_point
from ethernity.tasks.recovery_check import (
    GeneratedRecoveryCheckRequest,
    GeneratedRecoveryCheckResult,
)
from tests.support.desk_dialogs import OpenDialog, open_dialog

_FIXTURES = Path(__file__).parents[1] / "fixtures"
_SMALL = _FIXTURES / "v1_0/golden/base64/sharded_embedded/backup"
# A backup of ten pages, with three sheets.
_CHAIN = _FIXTURES / "v1_2/extension_golden/raw/large_raw_two_extension_chain/chain"
BACKUP, SHEET = _CHAIN / "qr_document.pdf", sorted(_CHAIN.glob("shard-*.pdf"))[0]
OTHER_BACKUP = _SMALL / "qr_document.pdf"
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
    """Stands in for the test of all PDFs. It waits for the test case, then passes or fails."""

    def __init__(self) -> None:
        self.requests: list[GeneratedRecoveryCheckRequest] = []
        self.error: Exception | None = None
        self.answer = threading.Event()
        self.answer.set()
        self.ended = threading.Event()

    @classmethod
    @contextmanager
    def in_place_of_the_real_one(cls) -> Iterator[Check]:
        stand_in = cls()
        with mock.patch.object(check_dialog, "check_generated_recovery", stand_in):
            yield stand_in

    def __call__(self, request: GeneratedRecoveryCheckRequest) -> GeneratedRecoveryCheckResult:
        self.requests.append(request)
        try:
            if not self.answer.wait(10):
                raise TimeoutError("The test case never let the check answer")
            cancellation_point()
            if self.error is not None:
                raise self.error
            return GeneratedRecoveryCheckResult(3, 2400, 3)
        finally:
            self.ended.set()


class OpenCheck(OpenDialog):
    """The dialog on screen."""

    async def test_the_pdfs(self) -> None:
        await self.wait_to_see("All the new PDFs")
        await self.press("down", "enter")

    async def test_a_page(self, scan: str) -> None:
        """Choose the first of the two tests, and type the name of a scan in the folder."""
        await self.wait_to_see("A printed page or a sheet")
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
    *,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[OpenCheck]:
    """Open the dialog over an empty Home, for the PDFs that ``make_request`` gives."""

    async with open_dialog(lambda: CheckDialog(make_request), size=size) as opened:
        dialog = OpenCheck(opened.desk, opened.host)
        dialog.answers = opened.answers
        yield dialog


__all__ = [
    "BACKUP",
    "OTHER_BACKUP",
    "SAVED",
    "SHEET",
    "Check",
    "OpenCheck",
    "closed",
    "open_check",
    "saved_pdfs",
    "scan_of",
]
