"""Measure the live terminal, including styles, without writing approved snapshots."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

from rich.cells import cell_len
from tests.support.pictures import _normalize_svg, photograph
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.update_tasks import HeldShardCount, ReplaceDesk
from tests.visual.test_desk_replace import _folder_that_exists, _pictured

from ethernity.app.desk.panels import replace

os.environ.update(COLORTERM="truecolor", TERM="xterm-256color")
os.environ.pop("NO_COLOR", None)


frames: list[str] = []


async def capture(size: Size) -> None:
    async def record(desk: ReplaceDesk, name: str, *expected: str, pending: bool = False) -> None:
        await desk.wait_to_see(*expected)
        svg = await photograph(desk.desk, at_work=("count",) if pending else ())
        app = desk.host
        frame = app.screen._compositor.render_update(
            full=True, screen_stack=app._background_screens
        )
        assert frame is not None
        rows = [
            [(c, str(s.style)) for strip in line for s in strip if not s.control for c in s.text]
            for line in frame.strips
        ]
        cols, height = size
        assert len(rows) == height
        assert all(cell_len("".join(c for c, _ in row)) == cols for row in rows)
        cells = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
        image = hashlib.sha256(_normalize_svg(svg).encode()).hexdigest()
        frames.append(f"{cols}x{height} {name} {cols * height} {cells} {image}")

    async with _pictured(size, answered=False) as desk:
        await record(desk, "question", "Did you ever print", "1 question left")
        await desk.press("n")
        await record(desk, "ready", "Review pages  r", "3 PDFs, 3 pages")
        await desk.press("down", "right", "right", "down", "right")
        await record(desk, "quorum", "plus any 3 of 5", "5 PDFs, 5 pages")
        await desk.press("down", "right")
        await record(desk, "both", "own shards", "Signing-key shards")
        await desk.options()
        await record(desk, "options", "More options")
        await desk.press("down", "down", "right")
        await record(desk, "override", "More options")
        await desk.press("escape")
        await desk.back()
        await record(desk, "changed", "2 options changed")
        await desk.press("up", "up", "up", "left")
        await record(desk, "signing", "The shards stay")
        await desk.press("tab", "right", "s")
        await record(desk, "print", "Letter")
        await desk.last_look()
        await record(desk, "confirm", "enter go")
    async with _pictured(size, check_folder=_folder_that_exists) as desk:
        await record(desk, "refused", "Already here", "Change folder  w")
    held = HeldShardCount()
    async with _pictured(size, count=held) as desk:
        try:
            await record(desk, "counting", "Counting pages", pending=True)
        finally:
            held.end.set()


if __name__ == "__main__":
    print(Path(replace.__file__), file=sys.stderr)
    for window in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW):
        asyncio.run(capture(window))
        print(*frames, sep="\n", flush=True)
        frames.clear()
