"""Pictures of Rebuild: what goes in, the passphrase in the guide, the options and the run."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from ethernity.tasks.backup_snapshot import OpenBackupSnapshot
from tests.support.desk_pictures import Picture, check_picture, photograph
from tests.support.desk_rebuild import RebuildDesk, pictured_rebuild
from tests.support.desk_restore import PICTURED
from tests.support.opened_backup import sheet, with_files, with_versions
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size

Take = Callable[[Size], Awaitable[str]]

WITH_SHEETS = with_files(PICTURED, sheets=(sheet(1), sheet(2), sheet(3)))
BARE = with_files(PICTURED, by_passphrase=True)
# The newest version was made without update 01, so it lacks the photo that came with that one.
_FILES = dict(PICTURED)
LACKING = with_versions(
    _FILES, _FILES | {"photos/summer.jpg": 70_000}, _FILES | {"notes.txt": 300}, by_passphrase=True
)


async def _asked(size: Size) -> str:
    async with pictured_rebuild(size, WITH_SHEETS) as desk:
        await desk.wait_to_see("1 question left", "about 9")
        return await photograph(desk.desk)


async def _bare(size: Size) -> str:
    async with pictured_rebuild(size, BARE) as desk:
        await desk.say_newest()
        await desk.wait_to_see("1 question left", "g print in guide", "about 2")
        return await photograph(desk.desk)


async def _lacking(size: Size) -> str:
    async with pictured_rebuild(size, LACKING) as desk:
        await desk.say_newest()
        await desk.wait_to_see("g print in guide", "not in this one", "left out.")
        return await photograph(desk.desk)


async def _agree(desk: RebuildDesk) -> None:
    await desk.say_newest()
    await desk.wait_to_see("g print in guide")
    await desk.press("g")


async def _bare_agreed(size: Size) -> str:
    async with pictured_rebuild(size, BARE) as desk:
        await _agree(desk)
        await desk.wait_to_see("You said it may be printed.", "Review pages  r")
        return await photograph(desk.desk)


def _options(*keys: str) -> Take:
    async def take(size: Size) -> str:
        async with pictured_rebuild(size, WITH_SHEETS) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Review pages  r")
            await desk.press("m")
            await desk.wait_to_see("More options", "esc close")
            await desk.press(*keys)
            await desk.wait_to_see("384 bytes")
            return await photograph(desk.desk)

    return take


def _look(title: str, found: OpenBackupSnapshot) -> Take:
    async def take(size: Size) -> str:
        async with pictured_rebuild(size, found) as desk:
            await (_agree(desk) if found is BARE else desk.say_newest())
            await desk.look(title)
            return await photograph(desk.desk)

    return take


def _done(title: str, create: str, found: OpenBackupSnapshot) -> Take:
    async def take(size: Size) -> str:
        async with pictured_rebuild(size, found) as desk:
            await (_agree(desk) if found is BARE else desk.say_newest())
            await desk.look(title)
            await desk.click(create)
            await desk.desk.until(lambda: bool(desk.run.states), "the run")
            await desk.end("Your new backup is ready")
            return await photograph(desk.desk)

    return take


PRINT_IT, MAKE_IT = "Print the passphrase in the guide?", "Create this new backup?"
PICTURES = [
    *(Picture("rebuild", size, _asked) for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    *(Picture("bare", size, _bare) for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Picture("bare-agreed", USUAL_WINDOW, _bare_agreed),
    *(Picture("rebuild-lacking", size, _lacking) for size in (USUAL_WINDOW, SMALLEST_WINDOW)),
    *(
        Picture("options-rebuild", size, _options("down", "left"))
        for size in (USUAL_WINDOW, LARGE_WINDOW)
    ),
    Picture("rebuild-confirm", USUAL_WINDOW, _look(MAKE_IT, WITH_SHEETS)),
    *(
        Picture("bare-confirm", size, _look(PRINT_IT, BARE))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("rebuild-done", USUAL_WINDOW, _done(MAKE_IT, "Create the PDFs", WITH_SHEETS)),
    *(
        Picture("bare-done", size, _done(PRINT_IT, "Create 3 PDFs", BARE))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
