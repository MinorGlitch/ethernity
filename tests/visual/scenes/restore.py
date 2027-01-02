"""Pictures of Restore: the files inside, where they go, the options, the run and how it ends."""

from __future__ import annotations

from typing import Any

from ethernity.jobs.shared.issues import JobIssue
from tests.support.opened_backup import locked_snapshot, sheet, with_files, with_versions
from tests.support.samples import (
    DOUBLE_WINDOW,
    LARGE_WINDOW,
    MANY_FILES,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
)
from tests.support.snapshots import Scene, Take
from tests.visual.setup import PICTURED, pictured_restore

MANY = with_files(MANY_FILES)
# Without signatures only the original can be opened, so there are no updates.
UNSIGNED = with_files(PICTURED, updates=0, signatures="missing", unsigned=True)
# Update 02 was made without update 01, so it lacks the photos that came with that one.
_WITH_PHOTOS = MANY_FILES | {"photos/summer.jpg": 70_000, "photos/winter.jpg": 80_000}
LACKING = with_versions(MANY_FILES, _WITH_PHOTOS, MANY_FILES | {"will-2026.pdf": 5_000})
# Down to the folder with the letters, into it, and to one of them.
_LETTERS = (*["down"] * 4, "right", *["down"] * 5)
FULL = JobIssue(
    code="SAVE_FOLDER_NOT_EMPTY", message="there are files in it already", section="output"
)


def _shows(*words: str, found: Any = None, keys: tuple[str, ...] = (), **options: Any) -> Take:
    """The panel, once it shows ``words`` after ``keys``."""

    async def take(scene: Scene) -> list[str]:
        async with pictured_restore(scene.size, *([found] if found else []), **options) as desk:
            if keys:
                await desk.wait_to_see("Restore files  r")
                await desk.press(*keys)
            await desk.wait_to_see(*words)
            return await scene.capture(desk.desk)

    return take


async def _unsigned(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, UNSIGNED) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("m")
        await desk.wait_to_see("More options")
        await desk.press("right", "escape")
        await desk.back()
        await desk.wait_to_see("Unsigned pages: allow", "Restore files  r")
        return await scene.capture(desk.desk)


async def _options(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, UNSIGNED) as desk:
        await desk.wait_to_see("Restore files  r")
        await desk.press("m")
        await desk.wait_to_see("More options", "esc close")
        await desk.press("right", "down")
        await desk.wait_to_see("enter choose")
        return await scene.capture(desk.desk)


async def _look(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size) as desk:
        await desk.look()
        return await scene.capture(desk.desk)


async def _look_at_many(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, MANY) as desk:
        await desk.look()
        return await scene.capture(desk.desk)


async def _all_written(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size) as desk:
        await desk.start()
        await desk.write_all()
        return await scene.capture(desk.desk, at_work=["run"])


async def _stopped(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size) as desk:
        await desk.start()
        await desk.write_all()
        await desk.press("escape")
        await desk.end("Stopped", "Nothing was saved")
        return await scene.capture(desk.desk)


async def _many_done(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, MANY, progress_only=len(MANY_FILES)) as desk:
        await desk.start()
        await desk.end("Your files are back")
        return await scene.capture(desk.desk)


async def _restoring(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, MANY, progress_only=172) as desk:
        await desk.start()
        desk.run.go_on_to("written 172")
        await desk.desk.until(lambda: desk.papers.done == 172, "172 restored files")
        await desk.wait_to_see("Restoring your files", "172 of 299 files")
        return await scene.capture(desk.desk, at_work=["run"])


async def _done(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size) as desk:
        await desk.start()
        await desk.end("Your files are back")
        return await scene.capture(desk.desk)


async def _done_unsigned(scene: Scene) -> list[str]:
    async with pictured_restore(scene.size, UNSIGNED) as desk:
        desk.run.verified = False
        await desk.start()
        await desk.end("Your files are back, not verified")
        return await scene.capture(desk.desk)


SCENES = [
    Scene(
        "restore-ready", _shows("Restore files  r"), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Scene("restore-locked", _shows("shard 2 or 3", found=locked_snapshot(sheet(1)))),
    Scene("restore-unsigned", _unsigned),
    Scene(
        "restore-lacking",
        _shows("not in this one:", "winter.jpg.", found=LACKING),
        (USUAL_WINDOW, SMALLEST_WINDOW),
    ),
    Scene("restore-no-place", _shows("Can't save here", refusal=FULL)),
    Scene(
        "large-restore",
        _shows("letter-04.pdf", found=MANY, keys=_LETTERS),
        (USUAL_WINDOW, LARGE_WINDOW),
    ),
    Scene(
        "large-restore-find",
        _shows(
            "6 found", "esc close find", found=MANY, keys=("slash", *"policy-1", "enter", "end")
        ),
    ),
    Scene("options-restore", _options),
    Scene("restore-confirm", _look, (USUAL_WINDOW, SMALLEST_WINDOW)),
    Scene("large-restore-confirm", _look_at_many, (USUAL_WINDOW, SMALLEST_WINDOW)),
    Scene("restoring", _all_written),
    Scene("large-restoring", _restoring),
    Scene("restore-stopped", _stopped),
    Scene("large-restored", _many_done, (USUAL_WINDOW, SMALLEST_WINDOW, DOUBLE_WINDOW)),
    Scene("restore-done", _done, (USUAL_WINDOW, LARGE_WINDOW)),
    Scene("done-unsigned", _done_unsigned),
]
