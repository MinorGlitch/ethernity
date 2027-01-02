"""The kit printed on the desk matches the chosen software, paper and preview."""

from __future__ import annotations

from contextlib import chdir
from importlib.resources import files
from pathlib import Path

import pytest
from pypdf import PdfReader

from ethernity.app.desk.app import DeskApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.kit import service
from ethernity.qr.codec import QrConfig
from ethernity.qr.scan import scan_qr_payloads
from tests.support.desk import open_desk, quick_clock

# Not one of the portability tests: their run has no built recovery kit to print.

NAME = "recovery_kit_qr.pdf"


async def make_kit(folder: Path) -> None:
    """Take the kit that scans, on Letter paper, and replace the old one."""
    with chdir(folder):
        app = DeskApp(settings_file=DEFAULT_CONFIG_PATH, clock=quick_clock())
        async with open_desk(app) as opened:
            await opened.press("k")
            await opened.until(lambda: opened.open_task == "kit", "Recovery kit")
            await opened.press("shift+tab", "s", "shift+tab", "down")
            await opened.until(
                lambda: (
                    opened.tasks.kit.variant == "scanner"
                    and opened.tasks.kit.paper_size == "LETTER"
                    and opened.sees("Review pages", "replaces the one here")
                ),
                "the pages of the kit",
                timeout=60,
            )
            preview = opened.text
            await opened.press("r")
            await opened.until(
                lambda: opened.sees("Replace the file that is here?", "enter go"), "the last look"
            )
            assert (folder / NAME).read_bytes() == b"old"
            await opened.press("up", "enter")
            await opened.until(
                lambda: opened.sees("Your kit is ready", "enter go"), "the result", timeout=120
            )
            assert opened.result is not None
            (document,) = opened.result.documents
            assert document.path == folder / NAME
            pages = PdfReader(document.path).pages
            assert document.pages == len(pages)
            assert f"1 PDF, {len(pages)} pages" in preview
            assert opened.sees(f"1 PDF, {len(pages)} pages, checked", NAME)
            for page in pages:
                assert (float(page.mediabox.width), float(page.mediabox.height)) == pytest.approx(
                    (612, 792), abs=0.1
                )
            await opened.press("escape")
            await opened.until(lambda: opened.open_task is None, "Home")


@pytest.mark.usefixtures("reuse_qr_images")
async def test_the_desk_prints_the_scanner_kit_on_letter_paper(tmp_path: Path) -> None:
    folder = tmp_path.resolve() / "paper"
    folder.mkdir()
    (folder / NAME).write_bytes(b"old")

    await make_kit(folder)

    assert list(folder.iterdir()) == [folder / NAME]
    scanner = files("ethernity.resources").joinpath("kit", "recovery_kit.scanner.bundle.html")
    expected = service.build_kit_qr_payloads(
        scanner.read_bytes(), service.DEFAULT_KIT_CHUNK_SIZE, QrConfig(error="L")
    )
    # Startup codes are printed twice. Every distinct code must be from the scanner bundle.
    assert set(scan_qr_payloads([folder / NAME])) == set(expected)
