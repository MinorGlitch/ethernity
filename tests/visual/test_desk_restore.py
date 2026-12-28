"""Pictures of Restore: the files inside, where they go, the options, the run and how it ends."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from ethernity.tasks.models import TaskIssue
from tests.support.desk_pictures import Picture, check_picture, photograph
from tests.support.desk_restore import PICTURED, pictured_restore
from tests.support.opened_backup import locked_snapshot, sheet, with_files, with_versions
from tests.support.samples import (
    DOUBLE_WINDOW,
    LARGE_WINDOW,
    MANY_FILES,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    Size,
)

Take = Callable[[Size], Awaitable[str]]

MANY = with_files(MANY_FILES)
# Without signatures only the original can be opened, so there are no updates.
UNSIGNED = with_files(PICTURED, updates=0, signatures="missing", unsigned=True)
# Update 02 was made without update 01, so it lacks the photos that came with that one.
_WITH_PHOTOS = MANY_FILES | {"photos/summer.jpg": 70_000, "photos/winter.jpg": 80_000}
LACKING = with_versions(MANY_FILES, _WITH_PHOTOS, MANY_FILES | {"will-2026.pdf": 5_000})
# Down to the folder with the letters, into it, and to one of them.
_LETTERS = (*["down"] * 4, "right", *["down"] * 5)
FULL = TaskIssue(
    code="SAVE_FOLDER_NOT_EMPTY", message="there are files in it already", section="output"
)


def _shows(*words: str, found: Any = None, keys: tuple[str, ...] = (), **options: Any) -> Take:
    """The panel, once it shows ``words`` after ``keys``."""

    async def take(size: Size) -> str:
        async with pictured_restore(size, *([found] if found else []), **options) as desk:
            if keys:
                await desk.wait_to_see("Restore files  r")
                await desk.press(*keys)
            await desk.wait_to_see(*words)
            return await photograph(desk.desk)

    return take


async def _unsigned(size: Size) -> str:
    async with pictured_restore(size, UNSIGNED) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("m")
        await desk.wait_to_see("More options")
        await desk.press("right", "escape")
        await desk.back()
        await desk.wait_to_see("Unsigned pages: allow", "Restore files  r")
        return await photograph(desk.desk)


async def _options(size: Size) -> str:
    async with pictured_restore(size, UNSIGNED) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("m")
        await desk.wait_to_see("More options", "esc close")
        await desk.press("right", "down")
        await desk.wait_to_see("enter choose")
        return await photograph(desk.desk)


async def _look(size: Size) -> str:
    async with pictured_restore(size) as desk:
        await desk.look()
        return await photograph(desk.desk)


async def _look_at_many(size: Size) -> str:
    async with pictured_restore(size, MANY) as desk:
        await desk.look()
        return await photograph(desk.desk)


async def _all_written(size: Size) -> str:
    async with pictured_restore(size) as desk:
        await desk.start()
        await desk.write_all()
        return await photograph(desk.desk, at_work=["run"])


async def _stopped(size: Size) -> str:
    async with pictured_restore(size) as desk:
        await desk.start()
        await desk.write_all()
        await desk.press("escape")
        await desk.end("Stopped", "Nothing was saved")
        return await photograph(desk.desk)


async def _many_done(size: Size) -> str:
    async with pictured_restore(size, MANY) as desk:
        await desk.start()
        await desk.end("Your files are back")
        return await photograph(desk.desk)


async def _restoring(size: Size) -> str:
    async with pictured_restore(size, MANY) as desk:
        await desk.start()
        desk.run.go_on_to("written 172")
        await desk.wait_to_see("Restoring your files", "of 299 files")
        return await photograph(desk.desk, at_work=["run"])


async def _done(size: Size) -> str:
    async with pictured_restore(size) as desk:
        await desk.start()
        await desk.end("Your files are back")
        return await photograph(desk.desk)


async def _done_unsigned(size: Size) -> str:
    async with pictured_restore(size, UNSIGNED) as desk:
        desk.run.verified = False
        await desk.start()
        await desk.end("Your files are back, not verified")
        return await photograph(desk.desk)


PICTURES = [
    *(
        Picture("restore-ready", size, _shows("Restore files  r"))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture(
        "restore-locked", USUAL_WINDOW, _shows("shard 2 or 3", found=locked_snapshot(sheet(1)))
    ),
    Picture("restore-unsigned", USUAL_WINDOW, _unsigned),
    *(
        Picture("restore-lacking", size, _shows("not in this one:", "winter.jpg.", found=LACKING))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("restore-no-place", USUAL_WINDOW, _shows("Can't save here", refusal=FULL)),
    *(
        Picture("large-restore", size, _shows("letter-04.pdf", found=MANY, keys=_LETTERS))
        for size in (USUAL_WINDOW, LARGE_WINDOW)
    ),
    Picture(
        "large-restore-find",
        USUAL_WINDOW,
        _shows("esc close find", found=MANY, keys=("slash", *"policy-1", "enter", "down")),
    ),
    Picture("options-restore", USUAL_WINDOW, _options),
    *(Picture("restore-confirm", size, _look) for size in (USUAL_WINDOW, SMALLEST_WINDOW)),
    *(
        Picture("large-restore-confirm", size, _look_at_many)
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("restoring", USUAL_WINDOW, _all_written),
    Picture("large-restoring", USUAL_WINDOW, _restoring),
    Picture("restore-stopped", USUAL_WINDOW, _stopped),
    *(
        Picture("large-restored", size, _many_done)
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, DOUBLE_WINDOW)
    ),
    *(Picture("restore-done", size, _done) for size in (USUAL_WINDOW, LARGE_WINDOW)),
    Picture("done-unsigned", USUAL_WINDOW, _done_unsigned),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
