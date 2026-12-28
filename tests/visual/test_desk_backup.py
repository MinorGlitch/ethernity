"""Pictures of New backup."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from ethernity.tasks.models import TaskIssue
from tests.support.desk_backup import HeldBackupCount
from tests.support.desk_pictures import Picture, check_picture, photograph, pictured_backup
from tests.support.samples import (
    LARGE_WINDOW,
    MANY_FILES,
    SMALLEST_WINDOW,
    TOO_MUCH,
    USUAL_WINDOW,
    Size,
)

_MANY = {"files": MANY_FILES, "chosen": tuple({name.split("/")[0]: 0 for name in MANY_FILES})}
_OVER = {"files": TOO_MUCH, "chosen": tuple({name.split("/")[0]: 0 for name in TOO_MUCH})}


def _new_backup(
    *keys: str, wait: str = "6 PDFs, about", then: str = "", **options: Any
) -> Callable[[Size], Awaitable[str]]:
    """New backup once it shows the words in ``wait``, and after the keys those in ``then``."""

    async def take(size: Size) -> str:
        async with pictured_backup(size, **options) as backup:
            await backup.wait_to_see(wait)
            await backup.press(*keys)
            await backup.wait_to_see(then)
            return await photograph(backup.desk)

    return take


async def _counting(size: Size) -> str:
    async with pictured_backup(size, count=HeldBackupCount()) as backup:
        await backup.wait_to_see("counting pages", "8 files")
        return await photograph(backup.desk, at_work=["count"])


async def _open_folder(size: Size) -> str:
    """The folder "legal" is open, as in the approved picture."""
    async with pictured_backup(size) as backup:
        await backup.wait_to_see("6 PDFs, about")
        await backup.light("legal")
        await backup.press("right")
        await backup.wait_to_see("will-2026.pdf")
        return await photograph(backup.desk)


def _lose_a_file(records: Path) -> None:
    (records / "recovery-codes.txt").unlink()


def _read_only(_folder: Path) -> TaskIssue:
    # No folder is read-only for everyone who runs the tests.
    return TaskIssue(
        code="SAVE_FOLDER_READ_ONLY", message="this folder is read-only", section="output"
    )


PICTURES = [
    Picture("backup-empty", USUAL_WINDOW, _new_backup(chosen=(), wait="Mark something")),
    *(
        Picture("backup-ready", size, _open_folder)
        for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Picture("backup-key", USUAL_WINDOW, _new_backup("tab", "down", "down")),
    Picture("backup-counting", USUAL_WINDOW, _counting),
    *(
        Picture("large-files", size, _new_backup(**_MANY))
        for size in (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Picture("large-find", USUAL_WINDOW, _new_backup("slash", *"polic", then="24 found", **_MANY)),
    Picture("large-over", USUAL_WINDOW, _new_backup(wait="Too much for paper", **_OVER)),
    Picture("large-biggest", USUAL_WINDOW, _new_backup("b", wait="Too much for paper", **_OVER)),
    Picture("gone-backup", USUAL_WINDOW, _new_backup(prepare=_lose_a_file, wait="1 file is gone")),
    Picture("save-readonly", USUAL_WINDOW, _new_backup(check_folder=_read_only, wait="read-only")),
    Picture("options-backup", USUAL_WINDOW, _new_backup("m", "down", "right", then="More options")),
    Picture(
        "options-chip", USUAL_WINDOW, _new_backup("m", "down", "left", "escape", then="density:")
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
