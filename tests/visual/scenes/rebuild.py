"""Pictures of Rebuild: what goes in, the passphrase in the guide, the options and the run."""

from __future__ import annotations

from ethernity.app.desk.opening.backup_snapshot import OpenBackupSnapshot
from tests.support.new_place_tasks import RebuildDesk
from tests.support.opened_backup import sheet, with_files, with_versions
from tests.support.samples import LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW
from tests.support.snapshots import Scene, Take
from tests.visual.setup import PICTURED, pictured_rebuild

WITH_SHEETS = with_files(PICTURED, sheets=(sheet(1), sheet(2), sheet(3)))
BARE = with_files(PICTURED, by_passphrase=True)
# The newest version was made without update 01, so it lacks the photo that came with that one.
_FILES = dict(PICTURED)
LACKING = with_versions(
    _FILES, _FILES | {"photos/summer.jpg": 70_000}, _FILES | {"notes.txt": 300}, by_passphrase=True
)


async def _asked(scene: Scene) -> list[str]:
    async with pictured_rebuild(scene.size, WITH_SHEETS) as desk:
        await desk.wait_to_see("1 question left", "about 9")
        return await scene.capture(desk.desk)


async def _bare(scene: Scene) -> list[str]:
    async with pictured_rebuild(scene.size, BARE) as desk:
        await desk.say_newest()
        await desk.wait_to_see("1 question left", "g print in guide", "about 2")
        return await scene.capture(desk.desk)


async def _lacking(scene: Scene) -> list[str]:
    async with pictured_rebuild(scene.size, LACKING) as desk:
        await desk.say_newest()
        await desk.wait_to_see("g print in guide", "not in this one", "left out.")
        return await scene.capture(desk.desk)


async def _agree(desk: RebuildDesk) -> None:
    await desk.say_newest()
    await desk.wait_to_see("g print in guide")
    await desk.press("g")


async def _bare_agreed(scene: Scene) -> list[str]:
    async with pictured_rebuild(scene.size, BARE) as desk:
        await _agree(desk)
        await desk.wait_to_see("You said it may be printed.", "Review pages  r")
        return await scene.capture(desk.desk)


def _options(*keys: str) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with pictured_rebuild(scene.size, WITH_SHEETS) as desk:
            await desk.say_newest()
            await desk.wait_to_see("Review pages  r")
            await desk.press("m")
            await desk.wait_to_see("More options", "esc close")
            await desk.press(*keys)
            await desk.wait_to_see("384 bytes")
            return await scene.capture(desk.desk)

    return take


def _look(title: str, found: OpenBackupSnapshot) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with pictured_rebuild(scene.size, found) as desk:
            await (_agree(desk) if found is BARE else desk.say_newest())
            await desk.look(title)
            return await scene.capture(desk.desk)

    return take


def _done(title: str, create: str, found: OpenBackupSnapshot) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with pictured_rebuild(scene.size, found) as desk:
            await (_agree(desk) if found is BARE else desk.say_newest())
            await desk.look(title)
            await desk.click(create)
            await desk.desk.until(lambda: bool(desk.run.states), "the run")
            await desk.end("Your new backup is ready")
            return await scene.capture(desk.desk)

    return take


PRINT_IT, MAKE_IT = "Print the passphrase in the guide?", "Create this new backup?"
SCENES = [
    Scene("rebuild", _asked, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("bare", _bare, (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("bare-agreed", _bare_agreed),
    Scene("rebuild-lacking", _lacking, (USUAL_WINDOW, SMALLEST_WINDOW)),
    Scene("options-rebuild", _options("down", "left"), (USUAL_WINDOW, LARGE_WINDOW)),
    Scene("rebuild-confirm", _look(MAKE_IT, WITH_SHEETS)),
    Scene("bare-confirm", _look(PRINT_IT, BARE), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("rebuild-done", _done(MAKE_IT, "Create the PDFs", WITH_SHEETS)),
    Scene(
        "bare-done",
        _done(PRINT_IT, "Create 3 PDFs", BARE),
        (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW),
    ),
]
