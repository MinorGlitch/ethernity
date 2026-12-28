"""Pictures of Recovery kit."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import pytest

from ethernity.tasks.kit import ApprovedKit, KitFileLook, KitPlace, PrintKitTaskState
from tests.support.desk_kit import USUAL_NAME, OpenKit, kit_refused_at_the_end, open_kit
from tests.support.desk_pictures import (
    ARCHIVE,
    LARGE_WINDOW,
    SMALLEST_WINDOW,
    USUAL_WINDOW,
    Picture,
    Size,
    check_picture,
    photograph,
)


@asynccontextmanager
async def _kit(size: Size, found: KitFileLook) -> AsyncIterator[OpenKit]:
    """Recovery kit in a folder that is on no disk, where a file is there or not."""

    def save_in_the_archive(kit: PrintKitTaskState) -> None:
        kit.output_path = ARCHIVE / USUAL_NAME

    def look(kit: PrintKitTaskState) -> KitPlace:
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


def _screen(*keys: str, then: str = "") -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with _kit(size, "taken") as kit:
            await kit.press(*keys)
            await kit.wait_to_see(then)
            return await photograph(kit.desk)

    return take


def _last_look(found: KitFileLook) -> Callable[[Size], Awaitable[str]]:
    async def take(size: Size) -> str:
        async with _kit(size, found) as kit:
            await kit.last_look()
            return await photograph(kit.desk)

    return take


async def _refused(size: Size) -> str:
    with mock.patch.object(ApprovedKit, "execute", kit_refused_at_the_end):
        async with _kit(size, "taken") as kit:
            await kit.last_look()
            await kit.press("up", "enter")
            await kit.wait_to_see("The kit was not replaced")
            return await photograph(kit.desk)


PICTURES = [
    *(Picture("kit", size, _screen()) for size in (USUAL_WINDOW, SMALLEST_WINDOW, LARGE_WINDOW)),
    Picture("kit-confirm", USUAL_WINDOW, _last_look("taken")),
    Picture("kit-confirm-new", USUAL_WINDOW, _last_look("free")),
    Picture("failed-kit", USUAL_WINDOW, _refused),
    *(
        Picture("options-kit", size, _screen("m", "left", then="1792 bytes"))
        for size in (USUAL_WINDOW, LARGE_WINDOW)
    ),
]


@pytest.mark.parametrize("picture", PICTURES, ids=str)
def test_it_looks_as_it_was_approved(picture: Picture, update_tui_snapshots: bool) -> None:
    check_picture(picture, update=update_tui_snapshots)
