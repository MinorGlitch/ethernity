"""Path labels keep the filename visible for wide characters."""

from __future__ import annotations

import asyncio

import pytest
from rich.cells import cell_len

from ethernity.app.widgets.static_text import PathLabel
from tests.support.app import run_app_test
from tests.support.widgets import WidgetApp


@pytest.mark.parametrize(
    "path,filename",
    [
        # Fits by character count but not by terminal cells.
        (
            "/tmp/\u5bb6\u65cf\u306e\u5927\u5207\u306a\u66f8\u985e/\u5fa9\u5143.pdf",
            "\u5fa9\u5143.pdf",
        ),
        # Needs shortening by either measure.
        (
            "/tmp/\u5bb6\u65cf\u306e\u5927\u5207\u306a\u66f8\u985e/\u5fa9\u5143\u7528\u306e\u6587\u66f8/"
            "\u5370\u5237\u7528\u5fa9\u5143\u30ad\u30c3\u30c8.pdf",
            "\u5370\u5237\u7528\u5fa9\u5143\u30ad\u30c3\u30c8.pdf",
        ),
        (
            "/tmp/" + "\U0001f5c2" * 6 + "\U0001f4c1" * 10 + "/\U0001f511kit.pdf",
            "\U0001f511kit.pdf",
        ),
        # Textual draws these wider than Python's Unicode tables report.
        ("/tmp/" + "\u4dc0" * 7 + "/kit.pdf", "kit.pdf"),
        ("/tmp/a-long-ascii-folder-name/kit.pdf", "kit.pdf"),
    ],
)
def test_path_label_keeps_the_filename_at_narrow_width(path: str, filename: str) -> None:
    async def run() -> None:
        label = PathLabel()
        label.styles.width = 24
        label.styles.height = 1
        async with run_app_test(WidgetApp(label), size=(60, 10)) as pilot:
            label.set_path(path, path)
            await pilot.pause()
            assert cell_len(path) > label.content_size.width == 24
            shown = label.render_line(0).text.rstrip()
            assert shown.endswith(filename)
            assert cell_len(shown) <= 24

    asyncio.run(run())


def test_path_label_drops_the_prefix_when_a_wide_filename_only_just_fits() -> None:
    filename = "\u5370\u5237\u7528\u5fa9\u5143\u30ad\u30c3\u30c8.pdf"
    width = cell_len(filename)

    async def run() -> None:
        label = PathLabel()
        label.styles.width = width
        label.styles.height = 1
        async with run_app_test(WidgetApp(label), size=(60, 10)) as pilot:
            label.set_path(f"/tmp/documents/{filename}", filename + " (current folder)")
            await pilot.pause()
            assert label.render_line(0).text == filename

    asyncio.run(run())
