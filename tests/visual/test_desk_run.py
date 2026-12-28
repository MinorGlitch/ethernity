"""Pictures of the last look, the run and how it ends."""

from __future__ import annotations

import errno
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from ethernity.render.errors import RenderValidationError
from ethernity.workflows.shared import issue_codes
from tests.support.desk_pictures import (
    LARGE_WINDOW,
    SMALLEST_WINDOW,
    UNREADABLE,
    USUAL_WINDOW,
    Picture,
    Size,
    check_picture,
    photograph,
    pictured_run,
)
from tests.support.desk_restore import unplugged_restore

_SMALLER_CODES = {
    "code": issue_codes.BACKUP_QR_CHUNK_SIZE_REDUCED,
    "message": "Raw words of the core",
    "details": {"requested_chunk_size": 1024, "effective_chunk_size": 744},
}


def _look(*, large: bool = False) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with pictured_run(size, large=large) as run:
            return await photograph(run.desk)

    return take


def _running(point: str, *words: str, large: bool = False) -> Callable[[Size], Awaitable[str]]:
    """The run at a point where it says ``words``."""

    async def take(size: Size) -> str:
        async with pictured_run(size, large=large) as run:
            await run.start()
            await run.go_on_to(point, *words)
            return await photograph(run.desk, at_work=["run"])

    return take


def _step(point: str, *words: str, large: bool = False) -> Callable[[Size], Awaitable[str]]:
    """The run at a point in the midst of a check, where it says ``words``."""

    async def take(size: Size) -> str:
        async with pictured_run(size, large=large, every_step=True) as run:
            await run.start()
            await run.go_before(run.run.points[run.run.points.index(point) + 1])
            await run.wait_to_see(*words)
            return await photograph(run.desk, at_work=["run"])

    return take


async def _key_failed(size: Size) -> str:
    async with pictured_run(size, every_step=True) as run:
        await run.start()
        await run.go_before("open")
        run.run.error = ValueError("the new pages don't open the backup")
        await run.go_to_the_end()
        await run.wait_to_see("It failed at 'Test the key'")
        return await photograph(run.desk)


async def _stopping(size: Size) -> str:
    async with pictured_run(size, every_step=True) as run:
        await run.start()
        await run.go_before("page 1 of 2")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        return await photograph(run.desk, at_work=["run"])


def _done(*warnings: dict[str, object]) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with pictured_run(size) as run:
            run.run.warnings = list(warnings)
            await run.finish("Your backup is ready")
            return await photograph(run.desk)

    return take


async def _stopped(size: Size) -> str:
    async with pictured_run(size) as run:
        await run.start()
        await run.go_on_to("checked 2", "Inventory, preparing")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        await run.go_to_the_end()
        return await photograph(run.desk)


def _failed(before: str, error: Callable[[Path], Exception]) -> Callable[[Size], Awaitable[str]]:
    """The end of a run that got an error just before a point.

    ``error`` is given the folder of the files that are backed up.
    """

    async def take(size: Size) -> str:
        async with pictured_run(size) as run:
            await run.start()
            await run.go_before(before)
            run.run.error = error(run.state.input_paths[0].parent)
            await run.go_to_the_end()
            return await photograph(run.desk)

    return take


def _no_right_to_read(records: Path) -> Exception:
    return PermissionError(errno.EACCES, "Permission denied", str(records / UNREADABLE))


def _bad_page(_records: Path) -> Exception:
    return RenderValidationError("A page can't be read back")


def _drive_unplugged(_records: Path) -> Exception:
    return OSError(errno.ENXIO, "Device not configured")


PICTURES = [
    *(
        Picture("backup-confirm", size, _look())
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("large-confirm", USUAL_WINDOW, _look(large=True)),
    Picture("backup-starting", USUAL_WINDOW, _running("reading", "Read files")),
    Picture("backup-working", USUAL_WINDOW, _running("drawn 2", "Recovery guide, checking")),
    *(
        Picture("large-working", size, _running("drawn 2", "Recovery guide, checking", large=True))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("backup-checking", USUAL_WINDOW, _running("testing", "open the backup?")),
    Picture("backup-half-checked", USUAL_WINDOW, _step("page 30 of 2", "Recovery guide, checking")),
    Picture("backup-stopping", USUAL_WINDOW, _stopping),
    Picture("backup-sheet-read", USUAL_WINDOW, _step("shard 1", "open the backup?")),
    *(
        Picture("backup-opened", size, _step("open", "✓ 8 files"))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("large-opened", USUAL_WINDOW, _step("open", "✓ 299 files", large=True)),
    Picture("backup-key-failed", USUAL_WINDOW, _key_failed),
    Picture("backup-saving", USUAL_WINDOW, _step("saving", "This can't be stopped now")),
    *(
        Picture("backup-done", size, _done())
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("done-density", USUAL_WINDOW, _done(_SMALLER_CODES)),
    Picture("stopped", USUAL_WINDOW, _stopped),
    *(
        Picture("failed-early", size, _failed("encrypting", _no_right_to_read))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("failed-page", USUAL_WINDOW, _failed("drawn 2", _bad_page)),
    Picture("failed-saving", USUAL_WINDOW, unplugged_restore(_drive_unplugged)),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
