"""Choosing a file after scrolling or loading facts."""

from __future__ import annotations

from ethernity.app.desk.file_rows import FileRow
from ethernity.app.desk.widgets.controls import FileTree
from tests.support.cells import stand

ROWS = (
    FileRow(key="/r/new", name="backup-new", folder=True),
    FileRow(key="/r/old", name="backup-old", folder=True, problem="loaded"),
    FileRow(key="/r/scans", name="scans", folder=True, count=9),
    FileRow(key="/r/list.csv", name="list.csv", folder=False, size=7_700, problem="not_backup"),
)


def choosing(rows: tuple[FileRow, ...], facts: dict[str, str] | None = None) -> FileTree:
    tree = FileTree(mode="choosing")
    tree.listed = {"": rows}
    tree.facts = facts or {}
    return tree


async def test_facts_that_come_later_are_shown_and_lose_their_codes() -> None:
    tree = choosing(ROWS)

    async with stand(tree) as opened:
        assert not opened.desk.sees("PDFs")
        tree.facts = {"/r/new": "2 PDFs\x1b[31m"}
        await opened.pilot.pause()
        assert opened.desk.sees("2 PDFs\ufffd[31m")


async def test_enter_on_a_row_out_of_view_shows_it_and_only_the_next_enter_chooses_it() -> None:
    tree = choosing(
        tuple(FileRow(key=f"/l/{n}", name=f"row-{n:03}", folder=False) for n in range(100))
    )

    async with stand(tree) as opened:
        await opened.press("down", "down")
        await opened.wheel(tree, 15)
        assert not opened.desk.sees("row-002")
        await opened.press("enter")
        assert opened.desk.sees("row-002")
        assert opened.screen.heard(FileTree.Chosen) == []
        await opened.press("enter")
        assert [said.row.key for said in opened.screen.heard(FileTree.Chosen)] == ["/l/2"]


async def test_the_screen_can_light_a_row_by_its_key() -> None:
    tree = choosing(
        tuple(FileRow(key=f"/l/{n}", name=f"row-{n:03}", folder=False) for n in range(100))
    )

    async with stand(tree) as opened:
        tree.light("/l/70")
        await opened.pilot.pause()
        assert opened.desk.sees("row-070")
        tree.light("/l/not-there")
        await opened.press("enter")
        assert [said.row.key for said in opened.screen.heard(FileTree.Chosen)] == ["/l/70"]
