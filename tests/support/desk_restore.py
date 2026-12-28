"""Restore an opened backup on the desk: made-up pages, and a run that waits for the test."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from unittest import mock

from pydantic import PrivateAttr
from textual import on

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.dialogs import TaskScreen
from ethernity.app.desk.files_picture import FilesFacts, FilesPicture
from ethernity.app.desk.restore_panel import RestorePanel
from ethernity.app.desk.run_screen import RunScreen
from ethernity.core.execution_control import begin_final_write, cancellation_point
from ethernity.publication import (
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.tasks.models import (
    TaskExecutionResult,
    TaskIssue,
    TaskResultDetail,
    TaskValidation,
)
from ethernity.tasks.restore import RestoreTaskState, restore_folder_in
from ethernity.tasks.run_ending import RunEnding
from ethernity.workflows.shared.events import emit_event
from tests.support.desk_dialogs import Host
from tests.support.desk_open import (
    Checker,
    MadeUp,
    OpenedBackup,
    Pages,
    open_backup,
    open_snapshot,
    with_their_changes,
)
from tests.support.desk_pictures import photograph
from tests.support.desk_run import HeldRun, Told
from tests.support.samples import ARCHIVE, CHOSEN, FILES, Size
from tests.support.waiting import wait_for_the_test

# The 8 files in the pictures: 56.8 KB.
PICTURED = {name: size for name, size in FILES.items() if name.startswith(CHOSEN)}
# What a run says about the signatures.
VERIFIED = "Signatures valid; newer updates may be missing"
NOT_VERIFIED = "Restored without verifying authenticity"


def with_versions(*versions: Mapping[str, int], **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose versions, from the original on, have these files, by their size."""

    snapshot = open_snapshot(len(versions) - 1, **changes)
    made = (
        replace(version, files=tuple(files.items()))
        for version, files in zip(snapshot.versions, versions, strict=True)
    )
    return replace(snapshot, versions=with_their_changes(made))


def with_files(files: Mapping[str, int], *, updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose newest version has these files. Each update added the next one."""

    each = list(files.items())
    versions = (dict(each[: len(each) - later]) for later in range(updates, -1, -1))
    return with_versions(*versions, **changes)


def _written(done: int, total: int) -> Told:
    return "progress", {
        "phase": "write",
        "current": done,
        "total": total,
        "unit": "files",
        "label": None,
        "details": {},
    }


class HeldFiles(HeldRun):
    """A restore that writes real files, and goes on to a point only when the test lets it.

    The points are "reading", "unlocking", "writing", then "written 1" and so on for each file,
    then "saving" and "end". ``verified`` is whether the run could check the signatures.
    """

    def __init__(self) -> None:
        super().__init__()
        self.verified = True
        self.restored: list[HeldRestore] = []
        self._files: tuple[tuple[str, int], ...] = ()

    def prepare_files(self, files: Iterable[tuple[str, int]]) -> None:
        self._files = tuple(files)
        total = len(self._files)
        written = {f"written {number}": [_written(number, total)] for number in range(1, total + 1)}
        self._script = {
            "reading": [("phase", {"id": "scan", "label": "Raw label"})],
            "unlocking": [("phase", {"id": "unlock", "label": "Raw label"})],
            "writing": [("phase", {"id": "write", "label": "Raw label"}), _written(0, total)],
            **written,
            "saving": [("phase", {"id": "save", "label": "Raw label"})],
            "end": [],
        }
        self.hold()

    def save(self, state: HeldRestore) -> TaskExecutionResult:
        self.restored.append(state)
        assert state.output_path is not None
        place = state.output_path
        staging = create_sibling_staging_dir(place)
        try:
            for point, events in self._script.items():
                self._reached[point].set()
                wait_for_the_test(self._gates[point], f"the run to {point!r}")
                if self.error is not None:
                    raise self.error
                cancellation_point()
                if point == "saving":
                    for warning in self.warnings:
                        emit_event("warning", **warning)
                    begin_final_write()
                    emit_event("destination", path=str(place))
                for name, payload in events:
                    emit_event(name, **payload)
            for name, size in self._files:
                path = staging / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(bytes(size))
            promote_staged_directory(staging, place)
        finally:
            if staging.exists():
                discard_staging_directory(staging)
        paths = tuple(place / name for name, _ in self._files)
        words = VERIFIED if self.verified else NOT_VERIFIED
        return self.afterwards(
            TaskExecutionResult(
                status="succeeded",
                message="Files restored.",
                output_paths=paths,
                details=(TaskResultDetail(key="trust_basis", label="Verification", value=words),),
            )
        )


class HeldRestore(RestoreTaskState):
    """What the user entered to restore a backup, which then runs as ``run`` says."""

    _run: HeldFiles = PrivateAttr(default_factory=HeldFiles)
    _pages: Pages = PrivateAttr(default_factory=Pages)

    @property
    def run(self) -> HeldFiles:
        return self._run

    @property
    def pages(self) -> Pages:
        return self._pages

    def assess_source(self) -> Any:
        """There are no pages to look at, but the look can fail."""
        self._pages.look()

    def prepare_review(self) -> None:
        """There is nothing to look at."""

    def validate_task(self) -> TaskValidation:
        return TaskValidation(sections=())

    def execute(self) -> TaskExecutionResult:
        return self._run.save(self)


class RestoreHost(Host):
    """The desk with a restore that waits for the test.

    With ``save_in`` the files go there, whatever folder is on screen.
    """

    def __init__(self, save_in: Path | None = None) -> None:
        self.run_of_files = HeldFiles()
        self.save_in = save_in
        super().__init__()

    @on(TaskScreen.RunAsked)
    def save_elsewhere(self, message: TaskScreen.RunAsked) -> None:
        # The app opens the last look at this job right after it.
        state = message.job.state
        if self.save_in is not None and isinstance(state, HeldRestore):
            state.output_path = self.save_in
            message.job = replace(message.job, places=(self.save_in,))

    @property
    def tasks(self) -> TaskModels:
        return self._tasks

    @tasks.setter
    def tasks(self, tasks: TaskModels) -> None:
        if not isinstance(tasks.restore, HeldRestore):
            held = HeldRestore(**{name: getattr(tasks.restore, name) for name in _RESTORE_FIELDS})
            held._run = self.run_of_files
            tasks = replace(tasks, restore=held)
        self._tasks = tasks


_RESTORE_FIELDS = tuple(RestoreTaskState.model_fields)


class RestoreDesk(OpenedBackup):
    """An opened backup with Restore in front, and the run that comes after."""

    host: RestoreHost

    @property
    def run(self) -> HeldFiles:
        return self.host.run_of_files

    @property
    def state(self) -> RestoreTaskState:
        return self.host.tasks.restore

    @property
    def pages(self) -> Pages:
        assert isinstance(self.state, HeldRestore)
        return self.state.pages

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    @property
    def papers(self) -> FilesFacts:
        """What the picture of the files is made from."""
        return self.host.screen.query_one(FilesPicture).facts

    async def write_all(self) -> None:
        """Let the run write every file, and wait until the picture knows. None is saved yet."""

        total = len(self.papers.files)
        self.run.go_on_to(f"written {total}")
        await self.desk.until(lambda: self.papers.done == total, f"{total} files")

    async def look(self) -> None:
        """Go on to the last look, and wait until the run can be started."""
        await self.wait_to_see("Restore files  r")
        await self.press("r")
        await self.wait_to_see("Restore these files?", "enter go")

    async def start(self) -> None:
        await self.look()
        await self.press("enter")
        await self.desk.until(lambda: bool(self.run.restored), "the run")

    async def end(self, *words: str) -> None:
        """Let the run end, however it does, and wait for words of the ending."""
        self.run.release()
        await self.desk.until(lambda: self.ending is not None, "the ending")
        await self.wait_to_see(*words, "enter go")


@asynccontextmanager
async def open_restore(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    check: Checker | None = None,
    check_folder: Callable[[Path], TaskIssue | None] | None = None,
    save_in: Path | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[RestoreDesk]:
    """Restore a made-up backup that lies in ``folder``. ``check`` looks at more pages for it."""

    snapshots = found or (open_snapshot(),)
    host = RestoreHost(save_in)
    # A bar that moved once could still be on screen when a picture is taken.
    host.animation_level = "none"
    versions = [version for version in snapshots[-1].versions if version.is_newest]
    host.run_of_files.prepare_files(versions[0].files if versions else ())
    panel = RestorePanel if check_folder is None else _panel(check_folder)
    async with open_backup(
        folder,
        read=MadeUp(*snapshots),
        check=check,
        source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
        panels={"restore": panel},
        size=size,
        host=host,
    ) as opened:
        desk = RestoreDesk(opened.desk, host)
        desk.screen = opened.screen
        try:
            yield desk
        finally:
            host.run_of_files.release()
            if not desk.desk.closed:
                await desk.desk.until(lambda: not host.busy, "the end of the run")


@asynccontextmanager
async def pictured_restore(
    size: tuple[int, int], *found: OpenBackupSnapshot, refusal: TaskIssue | None = None
) -> AsyncIterator[RestoreDesk]:
    """The same, with folders on screen that are the same on every machine and on no disk."""

    found = found or (with_files(PICTURED),)
    source = BackupSource("folder", (ARCHIVE / "backup-8d44f129",))
    with TemporaryDirectory() as folder:
        place = Path(folder).resolve() / "drive"
        place.mkdir()
        async with open_restore(
            place,
            *found,
            source=source,
            check_folder=lambda _path: refusal,
            save_in=place / "restored-files",
            size=size,
        ) as desk:
            yield desk


@contextmanager
def held_place() -> Iterator[Event]:
    """Hold back finding a place in the folder that the user chose, until the event is set."""

    end = Event()

    def find(chosen: Path) -> Path:
        wait_for_the_test(end, "finding a place in the chosen folder")
        return restore_folder_in(chosen)

    with mock.patch("ethernity.app.desk.restore_panel.restore_folder_in", find):
        try:
            yield end
        finally:
            end.set()


def unplugged_restore(error: Callable[[Path], Exception]) -> Callable[[Size], Awaitable[str]]:
    """The picture of a restore whose drive is gone right after the files were saved to it."""

    async def take(size: Size) -> str:
        async with pictured_restore(size) as desk:

            def unplug(result: TaskExecutionResult) -> TaskExecutionResult:
                drive = result.output_paths[0].parents[2]
                drive.rename(drive.with_name("unplugged"))
                raise error(drive)

            desk.run.afterwards = unplug
            await desk.start()
            await desk.end("Your files may be there")
            return await photograph(desk.desk)

    return take


def _panel(check_folder: Callable[[Path], TaskIssue | None]) -> type[RestorePanel]:
    class Checked(RestorePanel):
        def __init__(self, id: str) -> None:
            super().__init__(id, check_folder=check_folder)

    return Checked


__all__ = [
    "PICTURED",
    "HeldRestore",
    "RestoreDesk",
    "held_place",
    "open_restore",
    "pictured_restore",
    "unplugged_restore",
    "with_files",
    "with_versions",
]
