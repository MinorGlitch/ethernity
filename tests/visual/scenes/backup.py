"""Pictures of New backup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ethernity.jobs.shared.issues import JobIssue
from tests.support.samples import (
    LARGE_WINDOW,
    MANY_FILES,
    SMALLEST_WINDOW,
    TOO_MUCH,
    USUAL_WINDOW,
)
from tests.support.screens import HeldBackupCount
from tests.support.snapshots import Scene, Take
from tests.visual.setup import pictured_backup

_MANY = {"files": MANY_FILES, "chosen": tuple({name.split("/")[0]: 0 for name in MANY_FILES})}
_OVER = {"files": TOO_MUCH, "chosen": tuple({name.split("/")[0]: 0 for name in TOO_MUCH})}


def _new_backup(*keys: str, wait: str = "6 PDFs, about", then: str = "", **options: Any) -> Take:
    """New backup once it shows the words in ``wait``, and after the keys those in ``then``."""

    async def take(scene: Scene) -> list[str]:
        async with pictured_backup(scene.size, **options) as backup:
            await backup.wait_to_see(wait)
            await backup.press(*keys)
            await backup.wait_to_see(then)
            return await scene.capture(backup.desk)

    return take


async def _counting(scene: Scene) -> list[str]:
    async with pictured_backup(scene.size, count=HeldBackupCount()) as backup:
        await backup.wait_to_see("counting pages", "8 files")
        return await scene.capture(backup.desk, at_work=["count"])


async def _open_folder(scene: Scene) -> list[str]:
    """The folder "legal" is open, as in the approved picture."""
    async with pictured_backup(scene.size) as backup:
        await backup.wait_to_see("6 PDFs, about")
        await backup.light("legal")
        await backup.press("right")
        await backup.wait_to_see("will-2026.pdf")
        return await scene.capture(backup.desk)


def _lose_a_file(records: Path) -> None:
    (records / "recovery-codes.txt").unlink()


def _read_only(_folder: Path) -> JobIssue:
    # No folder is read-only for everyone who runs the tests.
    return JobIssue(
        code="SAVE_FOLDER_READ_ONLY", message="this folder is read-only", section="output"
    )


SCENES = [
    Scene("backup-empty", _new_backup(chosen=(), wait="Mark something")),
    Scene("backup-ready", _open_folder, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("backup-key", _new_backup("tab", "down", "down")),
    Scene("backup-counting", _counting),
    Scene("large-files", _new_backup(**_MANY), (USUAL_WINDOW, SMALLEST_WINDOW)),
    Scene("large-find", _new_backup("slash", *"polic", then="24 found", **_MANY)),
    Scene("large-over", _new_backup(wait="Too much for paper", **_OVER)),
    Scene("large-biggest", _new_backup("b", wait="Too much for paper", **_OVER)),
    Scene("gone-backup", _new_backup(prepare=_lose_a_file, wait="1 file is gone")),
    Scene("save-readonly", _new_backup(check_folder=_read_only, wait="read-only")),
    Scene("options-backup", _new_backup("m", "down", "right", then="More options")),
    Scene("options-chip", _new_backup("m", "down", "left", "escape", then="density:")),
]
