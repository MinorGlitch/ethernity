"""A recovery kit made on the screens of the desk is the one that ``ethernity run`` makes."""

from __future__ import annotations

from contextlib import chdir
from pathlib import Path

import pytest
from click.testing import CliRunner
from pypdf import PdfReader

from ethernity.app.desk.app import DeskApp
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.run.cli import cli
from tests.support.desk import open_desk, quick_clock
from tests.support.desk_backup import on_the_desk

# Not one of the portability tests: their run has no built recovery kit to print.

NAME = "recovery_kit_qr.pdf"


@on_the_desk
async def make_kit(folder: Path, pages: int) -> None:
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
                    and opened.sees(
                        f"1 PDF, {pages} pages", "Review pages", "replaces the one here"
                    )
                ),
                "the pages of the kit",
                timeout=60,
            )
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
            assert document.pages == pages
            assert opened.sees(f"1 PDF, {pages} pages, checked", NAME)
            await opened.press("escape")
            await opened.until(lambda: opened.open_task is None, "Home")


def test_a_kit_made_on_the_desk_has_the_pages_of_the_one_from_the_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    folder = tmp_path.resolve() / "paper"
    folder.mkdir()
    (folder / NAME).write_bytes(b"old")

    other = tmp_path / "command.pdf"
    command = ["print-kit", "--output", str(other), "--variant", "scanner", "--paper", "LETTER"]
    result = CliRunner().invoke(cli, [*command, "--yes"])
    assert result.exit_code == 0, result.output
    pages = len(PdfReader(other).pages)

    make_kit(folder, pages)

    assert list(folder.iterdir()) == [folder / NAME]
    assert len(PdfReader(folder / NAME).pages) == pages
