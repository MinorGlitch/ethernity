"""Pictures of the last look, the run and how it ends."""

from __future__ import annotations

import errno
from collections.abc import Callable
from pathlib import Path

from ethernity.jobs.shared.events import QrReduced
from ethernity.render.errors import RenderValidationError
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, UNREADABLE, USUAL_WINDOW
from tests.support.snapshots import Scene, Take
from tests.visual.setup import pictured_run, unplugged_restore

_SMALLER_CODES = QrReduced(requested=1024, effective=744, encrypted_bytes=9000)


def _look(*, large: bool = False) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with pictured_run(scene.size, large=large) as run:
            return await scene.capture(run.desk)

    return take


def _running(point: str, *words: str, large: bool = False) -> Take:
    """The run at a point where it says ``words``."""

    async def take(scene: Scene) -> list[str]:
        async with pictured_run(scene.size, large=large) as run:
            await run.start()
            await run.go_on_to(point, *words)
            return await scene.capture(run.desk, at_work=["run"])

    return take


def _step(point: str, *words: str, large: bool = False) -> Take:
    """The run at a point in the midst of a check, where it says ``words``."""

    async def take(scene: Scene) -> list[str]:
        async with pictured_run(scene.size, large=large, every_step=True) as run:
            await run.start()
            await run.go_before(run.run.points[run.run.points.index(point) + 1])
            await run.wait_to_see(*words)
            return await scene.capture(run.desk, at_work=["run"])

    return take


async def _key_failed(scene: Scene) -> list[str]:
    async with pictured_run(scene.size, every_step=True) as run:
        await run.start()
        await run.go_before("open")
        run.run.error = ValueError("the new pages don't open the backup")
        await run.go_to_the_end()
        await run.wait_to_see("It failed at 'Test the key'")
        return await scene.capture(run.desk)


async def _stopping(scene: Scene) -> list[str]:
    async with pictured_run(scene.size, every_step=True) as run:
        await run.start()
        await run.go_before("page 1 of 2")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        return await scene.capture(run.desk, at_work=["run"])


def _done(*warnings: QrReduced) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with pictured_run(scene.size) as run:
            run.run.warnings = list(warnings)
            await run.finish("Your backup is ready")
            return await scene.capture(run.desk)

    return take


async def _stopped(scene: Scene) -> list[str]:
    async with pictured_run(scene.size) as run:
        await run.start()
        await run.go_on_to("checked 2", "Inventory, preparing")
        await run.press("escape")
        await run.wait_to_see("Stopping")
        await run.go_to_the_end()
        return await scene.capture(run.desk)


def _failed(before: str, error: Callable[[Path], Exception]) -> Take:
    """The end of a run that got an error just before a point.

    ``error`` is given the folder of the files that are backed up.
    """

    async def take(scene: Scene) -> list[str]:
        async with pictured_run(scene.size) as run:
            await run.start()
            await run.go_before(before)
            run.run.error = error(run.host.tasks.backup.input_paths[0].parent)
            await run.go_to_the_end()
            return await scene.capture(run.desk)

    return take


def _no_right_to_read(records: Path) -> Exception:
    return PermissionError(errno.EACCES, "Permission denied", str(records / UNREADABLE))


def _bad_page(_records: Path) -> Exception:
    return RenderValidationError("A page can't be read back")


def _drive_unplugged(_records: Path) -> Exception:
    return OSError(errno.ENXIO, "Device not configured")


SCENES = [
    Scene("backup-confirm", _look(), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("large-confirm", _look(large=True)),
    Scene("backup-starting", _running("reading", "Read files")),
    Scene("backup-working", _running("drawn 2", "Recovery guide, checking")),
    Scene(
        "large-working",
        _running("drawn 2", "Recovery guide, checking", large=True),
        (USUAL_WINDOW, SMALLEST_WINDOW),
    ),
    Scene("backup-checking", _running("testing", "open the backup?")),
    Scene("backup-half-checked", _step("page 30 of 2", "Recovery guide, checking")),
    Scene("backup-stopping", _stopping),
    Scene("backup-sheet-read", _step("shard 1", "open the backup?")),
    Scene(
        "backup-opened", _step("open", "✓ 8 files"), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)
    ),
    Scene("large-opened", _step("open", "✓ 299 files", large=True)),
    Scene("backup-key-failed", _key_failed),
    Scene("backup-saving", _step("saving", "This can't be stopped now")),
    Scene("backup-done", _done(), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("done-density", _done(_SMALLER_CODES)),
    Scene("stopped", _stopped),
    Scene(
        "failed-early", _failed("encrypting", _no_right_to_read), (USUAL_WINDOW, SMALLEST_WINDOW)
    ),
    Scene("failed-page", _failed("drawn 2", _bad_page)),
    Scene("failed-saving", unplugged_restore(_drive_unplugged)),
]
