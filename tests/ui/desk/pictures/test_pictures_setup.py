"""The papers of the first setup, read from the lines they draw."""

from __future__ import annotations

from dataclasses import replace

from textual.containers import Container

from ethernity.app.desk.pictures.fan import (
    Paper,
    SetupPapers,
    SheetRow,
)
from tests.support.cells import (
    SAMPLE_PAGE,
    drawing,
    stand,
)


async def test_only_spare_sheets_are_dimmed_when_the_quorum_changes() -> None:
    picture = SetupPapers()
    picture.styles.width, picture.styles.height = 56, 30
    sheet = replace(SAMPLE_PAGE, title="SHARD DOCUMENT")
    sheets = tuple(Paper(sheet, f"SHARD {n}") for n in range(1, 6))
    row = SheetRow(Paper(SAMPLE_PAGE, "MAIN"), sheets, 5)
    picture.picture = row
    async with stand(Container(picture)) as opened:
        await opened.wait_to_see("SHARD 5")
        all_lit = drawing(picture)
        picture.picture = replace(row, needed=3)
        await opened.pilot.pause()
        await opened.pilot.wait_for_animation()
        some_lit = drawing(picture)
    assert all_lit.letters == some_lit.letters
    for number in range(1, 6):
        label = f"SHARD {number}"
        ((y, x),) = [
            (y, line.index(label)) for y, line in enumerate(all_lit.letters) if label in line
        ]
        # Compare the paper behind each label. Only the two spare sheets should change.
        assert (all_lit.halves[2 * y][x] != some_lit.halves[2 * y][x]) == (number > 3)
