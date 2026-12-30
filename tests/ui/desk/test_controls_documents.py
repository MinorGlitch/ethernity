"""The list of PDFs that will be printed, with how much of the pile each one is."""

from __future__ import annotations

import asyncio
import gc
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import replace

from textual.widgets import Input, Label, ListView

from ethernity.app.desk.printing.page_plan import DocumentRow
from ethernity.app.desk.widgets.controls import DocumentItem, DocumentList
from ethernity.app.desk.widgets.print_preview import PrintPreview
from tests.support.cells import OpenStand, stand

BACKUP = DocumentRow(kind="backup", name="Backup", pages=14)
GUIDE = DocumentRow(kind="guide", name="Recovery guide", pages=54)
SHEETS = DocumentRow(kind="sheet", name="Shards", pages=3)
ROWS = (BACKUP, GUIDE, SHEETS)


def filled(**options: object) -> DocumentList:
    documents = DocumentList(**options)  # type: ignore[arg-type]
    documents.documents = ROWS
    return documents


def lit(documents: DocumentList) -> str | None:
    item = documents.highlighted_child
    return item.document.name if isinstance(item, DocumentItem) else None


def line_of(opened: OpenStand, name: str) -> str:
    return next(line for line in opened.desk.text.splitlines() if name in line)


def with_documents(
    check: Callable[[OpenStand, DocumentList], Awaitable[None]],
    documents: DocumentList | None = None,
) -> None:
    async def run() -> None:
        control = filled() if documents is None else documents
        async with stand(control, Input()) as opened:
            await check(opened, control)

    asyncio.run(run())


def test_a_list_discarded_before_mount_leaves_no_unawaited_updates() -> None:
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        documents = filled()
        del documents
        gc.collect()
    assert not [w.message for w in caught if "was never awaited" in str(w.message)]


def test_each_document_has_its_name_and_pages() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        assert line_of(opened, "Backup").split()[-1] == "14"
        assert line_of(opened, "Recovery guide").split()[-1] == "54"
        assert "━" in line_of(opened, "Shards")

    with_documents(check)


def test_pages_that_are_not_known_have_no_number_and_no_bar() -> None:
    documents = DocumentList()
    documents.documents = (
        replace(BACKUP, pages=None, counting=True),
        replace(GUIDE, pages=None),
        DocumentRow(kind="kit", name="Kit [offline]", pages=0),
    )

    async def check(opened: OpenStand, documents: DocumentList) -> None:
        assert line_of(opened, "Backup").split() == ["■", "Backup", "…"]
        assert line_of(opened, "Recovery guide").split() == ["■", "Recovery", "guide"]
        assert line_of(opened, "Kit").split()[-1] == "0"
        assert opened.desk.sees("Kit [offline]")

    with_documents(check, documents)


def test_a_word_of_a_name_can_stand_out() -> None:
    documents = DocumentList()
    documents.documents = (BACKUP, replace(GUIDE, name="Guide with", chip="passphrase"))

    async def check(opened: OpenStand, documents: DocumentList) -> None:
        assert opened.desk.sees("■ Guide with")
        chips = [str(chip.render()) for chip in documents.query(".chip").results(Label)]
        assert chips == ["passphrase"]

    with_documents(check, documents)


def test_keys_and_clicks_light_a_document_and_say_which() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        assert lit(documents) == "Backup"
        await opened.press("down", "down", "down", "up")
        assert lit(documents) == "Recovery guide"
        sheets = next(item for item in documents.query(DocumentItem) if item.document == SHEETS)
        await opened.click(sheets)
        assert lit(documents) == "Shards"
        assert documents.has_focus
        assert opened.screen.heard(ListView.Highlighted)[-1].item is sheets

    with_documents(check)


def test_left_and_right_ask_for_another_design() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        keys = " ".join(opened.desk.text.splitlines()[-1].split())
        assert keys == "↑↓ look at each document ←→ design"
        await opened.press("right", "left")
        assert [said.step for said in opened.screen.heard(DocumentList.DesignStepped)] == [1, -1]
        assert lit(documents) == "Backup"

    with_documents(check)


def test_a_disabled_list_does_nothing() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        await opened.click(documents, (3, 2))
        await opened.press("right", "down")
        assert lit(documents) == "Backup"
        assert opened.screen.heard(DocumentList.DesignStepped) == []

    with_documents(check, filled(disabled=True))


def test_the_guide_is_selected_even_if_the_list_mounts_after_the_first_refresh() -> None:
    async def run() -> None:
        preview = PrintPreview()
        async with stand(preview) as opened:
            documents = preview.query_one(DocumentList)
            ready = asyncio.Event()
            documents.call_next(ready.wait)
            documents.documents = ROWS
            preview.select("guide")
            preview.call_after_refresh(ready.set)
            await opened.desk.until(lambda: lit(documents) == GUIDE.name, "the guide selected")

    asyncio.run(run())


def test_counted_pages_keep_the_document_and_the_focus() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        documents.focus()
        await opened.press("down")
        item = documents.highlighted_child
        documents.documents = (BACKUP, replace(GUIDE, pages=60), SHEETS)
        await opened.pilot.pause()
        assert documents.highlighted_child is item
        assert documents.has_focus
        assert line_of(opened, "Recovery guide").split()[-1] == "60"

    with_documents(check)


def test_a_word_that_begins_or_stops_to_stand_out_is_drawn_again() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        guide = replace(GUIDE, name="Guide with")
        documents.documents = (BACKUP, guide, SHEETS)
        await opened.desk.until(lambda: opened.desk.sees("Guide with"), "the guide")
        assert not opened.desk.sees("secret")
        documents.documents = (BACKUP, replace(guide, chip="secret"), SHEETS)
        await opened.desk.until(lambda: opened.desk.sees("secret"), "the word")
        assert "secret" in line_of(opened, "Guide with")
        documents.documents = (BACKUP, guide, SHEETS)
        await opened.desk.until(lambda: not opened.desk.sees("secret"), "no such word")
        assert opened.desk.sees("Guide with")

    with_documents(check)


def test_the_document_stays_when_others_come_and_go() -> None:
    async def check(opened: OpenStand, documents: DocumentList) -> None:
        documents.focus()
        await opened.press("down", "down")
        inventory = DocumentRow(kind="inventory", name="Inventory", pages=2)
        documents.documents = (BACKUP, GUIDE, inventory, SHEETS)
        await opened.pilot.pause()
        assert lit(documents) == "Shards"
        documents.documents = (BACKUP, GUIDE, inventory)
        await opened.pilot.pause()
        assert lit(documents) == "Inventory"
        assert documents.has_focus

    with_documents(check)
