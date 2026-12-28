"""Open Recovery kit in a folder of the test's own, and use it the way a person does."""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import mock

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.kit import Kit
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.tasks.kit import (
    KitCount,
    KitPlace,
    KitVariant,
    PrintKitTaskState,
    look_at_kit_place,
)
from ethernity.tasks.models import CreatedDocument, TaskExecutionResult
from ethernity.tasks.settings import SettingsTaskState
from ethernity.workflows.shared.events import emit_finalizing, emit_phase
from tests.support.desk import open_desk
from tests.support.desk_dialogs import Host, OpenDialog
from tests.support.waiting import wait_for_the_test

USUAL_NAME = "recovery_kit_qr.pdf"


def quick_kit_count(state: PrintKitTaskState, variant: KitVariant) -> KitCount:
    """What counting finds for the usual design, made up at once."""
    return KitCount(key=state.count_key(variant), pages=5 if variant == "lean" else 6)


class HeldKitCount:
    """Counts that end only when the test says so. ``counted`` has what each was for."""

    def __init__(self) -> None:
        self.end = Event()
        self.counted: list[KitVariant] = []

    def __call__(self, state: PrintKitTaskState, variant: KitVariant) -> KitCount:
        self.counted.append(variant)
        wait_for_the_test(self.end, "the count of the pages")
        return quick_kit_count(state, variant)


def kit_saved_at_once(kit: PrintKitTaskState) -> TaskExecutionResult:
    """A run that saves a file in no time. It is no PDF, so nothing may open it."""
    kit.output_path.write_bytes(b"a kit")
    return TaskExecutionResult(
        status="succeeded",
        message="made",
        output_paths=(kit.output_path,),
        documents=(CreatedDocument(path=kit.output_path, kind="kit", pages=5),),
    )


def kit_refused_at_the_end(kit: PrintKitTaskState) -> TaskExecutionResult:
    """A run that gets as far as saving, where the disk refuses the file."""
    for phase in ("prepare", "output", "render", "verify"):
        emit_phase(phase=phase, label="Raw label of the core")
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(kit.output_path))


class OpenKit(OpenDialog):
    """Recovery kit on screen."""

    @property
    def state(self) -> PrintKitTaskState:
        """The kit that the app would make now."""
        return self.host.tasks.kit

    async def last_look(self) -> None:
        """Go on to the last look, and wait until the run can be started or refused."""
        await self.press("r")
        await self.wait_for_last_look()

    async def wait_for_last_look(self) -> None:
        await self.wait_to_see("Go back", "enter go")

    async def back_on_the_kit(self) -> None:
        await self.desk.until(lambda: self.desk.open_task == "kit", "Recovery kit")

    async def name_the_file(self, name: str) -> None:
        """Save the kit under another name in the folder on show."""
        await self.press("w")
        await self.wait_to_see("Save the kit as")
        await self.press("ctrl+u")
        await self.type(name)
        await self.press("enter")


@asynccontextmanager
async def open_kit(
    folder: Path,
    *,
    count: Callable[[PrintKitTaskState, KitVariant], KitCount] = quick_kit_count,
    look_at_place: Callable[[PrintKitTaskState], KitPlace] = look_at_kit_place,
    open_pdfs: Callable[[tuple[Path, ...]], None] | None = None,
    prepare: Callable[[PrintKitTaskState], None] | None = None,
    shown_folder: Path | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[OpenKit]:
    """Start the desk in ``folder`` and open Recovery kit.

    ``prepare`` chooses something before. ``shown_folder`` is where the screen says that it is.
    """
    host = Host()
    host.tasks = TaskModels.fresh(SettingsTaskState.from_current(DEFAULT_CONFIG_PATH))
    if prepare is not None:
        prepare(host.tasks.kit)
    more = {} if open_pdfs is None else {"open_pdfs": open_pdfs}
    with (
        chdir(folder),
        TemporaryDirectory() as cache,
        # Samples are kept there. Without this it is the cache of whoever runs the tests.
        mock.patch("ethernity.app.desk.kit.user_cache_dir_path", return_value=Path(cache)),
    ):
        async with open_desk(host, size=size) as desk:
            opened = OpenKit(desk, host)
            screen = Kit(host.task_states, count=count, look_at_place=look_at_place, **more)
            if shown_folder is not None:
                screen.folder = shown_folder
            host.call_later(host.push_screen, screen, opened.answers.append)
            await desk.until(lambda: host.screen is screen, "Recovery kit")
            await opened.wait_to_see("esc home")
            yield opened


__all__ = [
    "USUAL_NAME",
    "HeldKitCount",
    "OpenKit",
    "open_kit",
    "quick_kit_count",
    "kit_refused_at_the_end",
    "kit_saved_at_once",
]
