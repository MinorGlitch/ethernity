"""The papers on Home, read from the lines they draw."""

from __future__ import annotations

from dataclasses import replace

from textual.containers import Container

from ethernity.app.desk.pictures.fan import Fan, PageFan, Paper
from ethernity.app.desk.printing.page_sketch import (
    PrintedDocument,
    page_sketch,
)
from tests.support.cells import (
    SAMPLE_PAGE,
    drawing,
    stand,
)


async def test_changing_tasks_removes_the_previous_documents() -> None:
    papers = PageFan()
    main = Paper(SAMPLE_PAGE, "MAIN")
    sheet = Paper(replace(SAMPLE_PAGE, title="SHARD DOCUMENT"), "SHARD 1")
    guide = Paper(replace(SAMPLE_PAGE, title="RECOVERY DOCUMENT"), "RECOVERY")
    papers.fan = Fan("backup", (main, guide, sheet, replace(sheet, name="SHARD 2")))
    async with stand(Container(papers)) as opened:
        await opened.wait_to_see("SHARD 1")
        kit = page_sketch("no such design", "A4", PrintedDocument("kit", "kit"))
        papers.fan = Fan("kit", (Paper(kit, "KIT"),))
        await opened.wait_to_see("RECOVERY KIT")
        assert not opened.desk.sees("SHARD 1")
        assert opened.desk.app.get_css_variables()["paper"].lower() in drawing(papers).colours()
        papers.fan = None
        await opened.desk.until(lambda: not opened.desk.sees("RECOVERY KIT"), "empty space")
        assert len(drawing(papers).colours()) == 1
