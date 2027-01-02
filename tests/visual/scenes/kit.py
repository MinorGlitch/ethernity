"""Pictures of Recovery kit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from ethernity.jobs.kit import service
from ethernity.jobs.kit.service import KitFileLook, KitPlace, KitRequest
from tests.support.samples import ARCHIVE, LARGE_WINDOW, SMALLEST_WINDOW, USUAL_WINDOW, Size
from tests.support.screens import USUAL_NAME, OpenKit, kit_refused_at_the_end, open_kit
from tests.support.snapshots import Scene, Take


@asynccontextmanager
async def _kit(size: Size, found: KitFileLook) -> AsyncIterator[OpenKit]:
    """Recovery kit in a folder that is on no disk, where a file is there or not."""

    def save_in_the_archive(kit: KitRequest) -> None:
        kit.output_path = ARCHIVE / USUAL_NAME

    def look(kit: KitRequest) -> KitPlace:
        return KitPlace(path=kit.destination, found=found)

    with TemporaryDirectory() as folder:
        async with open_kit(
            Path(folder),
            look_at_place=look,
            prepare=save_in_the_archive,
            shown_folder=ARCHIVE,
            size=size,
        ) as kit:
            await kit.wait_to_see("1 PDF, 5 pages", "6 pages")
            yield kit


def _screen(*keys: str, then: str = "") -> Take:
    async def take(scene: Scene) -> list[str]:
        async with _kit(scene.size, "taken") as kit:
            await kit.press(*keys)
            await kit.wait_to_see(then)
            return await scene.capture(kit.desk)

    return take


def _last_look(found: KitFileLook) -> Take:
    async def take(scene: Scene) -> list[str]:
        async with _kit(scene.size, found) as kit:
            await kit.last_look()
            return await scene.capture(kit.desk)

    return take


async def _refused(scene: Scene) -> list[str]:
    with mock.patch.object(service, "create_kit", kit_refused_at_the_end):
        async with _kit(scene.size, "taken") as kit:
            await kit.last_look()
            await kit.press("up", "enter")
            await kit.wait_to_see("The kit was not replaced")
            return await scene.capture(kit.desk)


SCENES = [
    Scene("kit", _screen(), (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Scene("kit-confirm", _last_look("taken")),
    Scene("kit-confirm-new", _last_look("free")),
    Scene("failed-kit", _refused),
    Scene("options-kit", _screen("m", "left", then="1792 bytes"), (USUAL_WINDOW, LARGE_WINDOW)),
]
