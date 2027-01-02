"""The page on New backup with the next ones behind it, read from the lines it draws."""

from __future__ import annotations

import re
from dataclasses import replace

from textual.containers import Container

from ethernity.app.desk.pictures.page import Document, PageView
from tests.support.cells import (
    PAGE as PLAIN_PAGE,
    drawing,
    stand,
)

BACKUP = Document(kind="backup", page=PLAIN_PAGE, name="MAIN", pages=14)


async def test_only_a_counted_page_has_a_number() -> None:
    view = PageView()
    view.document = replace(BACKUP, pages=None)
    async with stand(Container(view)) as opened:
        await opened.wait_to_see("MAIN DOCUMENT")
        assert not re.search(r"\d|PAGE|about", "".join(drawing(view).letters))
        view.planned = True
        view.document = BACKUP
        await opened.wait_to_see("PAGE 1 / about 14")
        view.planned = False
        view.number = 14
        await opened.wait_to_see("PAGE 14 / 14")
        view.document = None
        await opened.desk.until(lambda: not opened.desk.sees("PAGE"), "a cleared preview")


async def test_a_tiny_preview_never_shows_an_estimate_as_an_exact_count() -> None:
    view = PageView()
    view.styles.width, view.styles.height = 12, 6
    view.document = BACKUP
    view.planned = True
    async with stand(Container(view)):
        assert not re.search(r"\d", "".join(drawing(view).letters))


async def test_the_guide_that_holds_the_passphrase_shows_it() -> None:
    view = PageView()
    view.document = guide = replace(BACKUP, kind="guide")
    async with stand(Container(view)) as opened:
        warning = opened.desk.app.get_css_variables()["warning"].lower()
        assert warning not in drawing(view).colours()
        view.document = replace(guide, holds_passphrase=True)
        picture = drawing(view)
        assert warning in picture.colours()
        assert "PASSPHRASE" in " ".join(picture.letters)
