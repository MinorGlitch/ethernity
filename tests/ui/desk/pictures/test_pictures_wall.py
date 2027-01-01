"""The pages of all documents on the last look and during a run, read from the lines they draw."""

from __future__ import annotations

import re
from dataclasses import replace

from textual.containers import VerticalScroll

from ethernity.app.desk.pictures.wall import PageWall, PaperState, Pile
from tests.support.cells import drawing, pile as sample_pile, stand

# The room beside the last look in the usual and in a large window.
USUAL, LARGE = (68, 31), (106, 40)


def _piles(
    *states: PaperState, rest: PaperState = "inked", sheets: int = 3, key_sheets: int = 0
) -> tuple[Pile, ...]:
    """The PDFs of a usual backup in the order in which they are made."""
    piles = (
        sample_pile("backup", 14, rest),
        sample_pile("guide", 54, rest),
        sample_pile("inventory", 2, rest),
        *(sample_pile("sheet", 1, rest, n) for n in range(1, sheets + 1)),
        *(sample_pile("signing_sheet", 1, rest, n) for n in range(1, key_sheets + 1)),
    )
    changed = tuple(replace(pile, state=state) for pile, state in zip(piles, states, strict=False))
    return changed + piles[len(states) :]


async def test_many_sheets_can_be_reached_by_scrolling() -> None:
    wall = PageWall()
    wall.piles = _piles(sheets=20, key_sheets=20)
    holder = VerticalScroll(wall)
    holder.styles.width, holder.styles.height = USUAL
    async with stand(holder):
        assert holder.max_scroll_y > 0
        labels = "  ".join(line for line in drawing(wall).letters if "■" in line)
        assert labels.count("■") == 43
        assert re.findall(r"Shard (\d+)", labels) == [str(n) for n in range(1, 21)]


async def test_an_estimate_and_a_passphrase_are_always_identified() -> None:
    wall = PageWall()
    backup, guide, *rest = _piles()
    wall.piles = (
        backup,
        replace(guide, document=replace(guide.document, holds_passphrase=True)),
        *rest,
    )
    wall.planned = True
    holder = VerticalScroll(wall)
    holder.styles.width, holder.styles.height = LARGE
    async with stand(holder, size=(120, 45)) as opened:
        await opened.wait_to_see("! Recovery guide", "PAGE 1 / about 14")
        assert opened.desk.text.count("PAGE 1 / 1") == 3
        wall.planned = False
        await opened.wait_to_see("PAGE 1 / 14")
        assert "about" not in opened.desk.text


async def test_the_colours_of_the_states_come_from_the_theme() -> None:
    wall = PageWall()
    wall.piles = _piles("checked", "failed", "empty")
    async with stand(VerticalScroll(wall)) as opened:
        colours = opened.desk.app.get_css_variables()
        shown = opened.desk.colours
        for name in ("success", "error", "doc-sheet", "raised-quiet"):
            assert colours[name].lower() in shown
        wall.piles = _piles(rest="checked")
        await opened.desk.until(lambda: opened.desk.text.count("✓") == 6, "a tick for each PDF")
        assert colours["error"].lower() not in opened.desk.colours
        wall.piles = _piles("preparing", rest="given up")
        await opened.desk.until(lambda: opened.desk.text.count("■") == 1, "the square")
        assert colours["doc-backup"].lower() in opened.desk.colours
        # The tick stays, but it promises nothing.
        assert colours["success"].lower() not in opened.desk.colours
