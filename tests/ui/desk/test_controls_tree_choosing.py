"""The list of files where one is chosen: its columns, its lit row, and what enter chooses."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ethernity.app.desk.file_rows import FileRow
from ethernity.app.desk.widgets.controls import FileTree
from tests.support.cells import OpenStand, stand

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


def lines(tree: FileTree) -> list[str]:
    shown = [tree.render_line(y).text.rstrip() for y in range(tree.size.height)]
    return [line for line in shown if line]


def looks(tree: FileTree, y: int) -> dict[str, tuple[object, object]]:
    """For each piece of a row: the colour of its letters and the one behind them."""
    return {
        part.text.strip(): (part.style.color, part.style.bgcolor)
        for part in tree.render_line(y)
        if part.style is not None and part.text.strip()
    }


def with_tree(tree: FileTree, check: Callable[[OpenStand], Awaitable[None]]) -> None:
    async def run() -> None:
        async with stand(tree) as opened:
            await check(opened)

    asyncio.run(run())


def test_the_facts_stand_below_each_other_right_after_the_names() -> None:
    tree = choosing(ROWS, {"/r/new": "2 PDFs"})

    async def check(opened: OpenStand) -> None:
        new, old, scans, listed = lines(tree)
        assert new.split() == ["▸", "backup-new/", "2", "PDFs"]
        assert old.split()[-1] == "loaded"
        assert scans.split() == ["▸", "scans/", "9", "files"]
        assert listed.split() == ["list.csv", "not", "a", "backup", "7.7", "KB"]
        places = {new.index("2 PDFs"), old.index("loaded"), scans.index("9 files")}
        assert places == {listed.index("not a backup")} == {32}

    with_tree(tree, check)


def test_a_long_name_moves_the_facts_and_a_very_long_one_is_cut() -> None:
    names = ("n" * 40, "short")
    long = tuple(FileRow(key=name, name=name, folder=False) for name in names)
    tree = choosing(long, {name: "2 PDFs" for name in names})

    async def check(opened: OpenStand) -> None:
        first, second = lines(tree)
        assert "n" * 40 in first
        assert first.index("2 PDFs") == second.index("2 PDFs") > 42
        tree.listed = {
            **tree.listed,
            "": (FileRow(key="short", name="界" * 90, folder=False, size=825),),
        }
        await opened.pilot.pause()
        (only,) = lines(tree)
        assert "…" in only
        assert only.endswith("825 B")
        assert "2 PDFs" in only

    with_tree(tree, check)


def test_facts_that_come_later_are_shown_and_lose_their_codes() -> None:
    tree = choosing(ROWS)

    async def check(opened: OpenStand) -> None:
        assert not opened.desk.sees("PDFs")
        tree.facts = {"/r/new": "2 PDFs\x1b[31m"}
        await opened.pilot.pause()
        assert opened.desk.sees("2 PDFs\ufffd[31m")

    with_tree(tree, check)


def test_the_lit_row_has_one_colour_and_a_row_that_can_not_be_used_is_dim() -> None:
    tree = choosing(ROWS, {"/r/new": "2 PDFs"})

    async def check(opened: OpenStand) -> None:
        lit, dim, usual = looks(tree, 0), looks(tree, 1), looks(tree, 2)
        assert len(set(lit.values())) == 1
        assert lit["2 PDFs"][1] != usual["scans/"][1]
        assert dim["backup-old/"] == dim["loaded"]
        assert dim["backup-old/"][0] != usual["scans/"][0]
        # Without the focus it is an ordinary row again.
        opened.screen.set_focus(None)
        await opened.pilot.pause()
        assert looks(tree, 0)["backup-new/"][0] == usual["scans/"][0]

    with_tree(tree, check)


def test_enter_on_a_row_out_of_view_shows_it_and_only_the_next_enter_chooses_it() -> None:
    tree = choosing(
        tuple(FileRow(key=f"/l/{n}", name=f"row-{n:03}", folder=False) for n in range(100))
    )

    async def check(opened: OpenStand) -> None:
        await opened.press("down", "down")
        await opened.wheel(tree, 15)
        assert not opened.desk.sees("row-002")
        await opened.press("enter")
        assert opened.desk.sees("row-002")
        assert opened.screen.heard(FileTree.Chosen) == []
        await opened.press("enter")
        assert [said.row.key for said in opened.screen.heard(FileTree.Chosen)] == ["/l/2"]

    with_tree(tree, check)


def test_the_screen_can_light_a_row_by_its_key() -> None:
    tree = choosing(
        tuple(FileRow(key=f"/l/{n}", name=f"row-{n:03}", folder=False) for n in range(100))
    )

    async def check(opened: OpenStand) -> None:
        tree.light("/l/70")
        await opened.pilot.pause()
        assert opened.desk.sees("row-070")
        tree.light("/l/not-there")
        await opened.press("enter")
        assert [said.row.key for said in opened.screen.heard(FileTree.Chosen)] == ["/l/70"]

    with_tree(tree, check)
