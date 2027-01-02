"""Rebuild or restore an opened backup on the desk, into a new place.

The pages are made up, and the run waits for the test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Generic, TypeVar
from unittest import mock

from textual import on

from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.outcome import SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.panels import rebuild as rebuild_panel, restore as restore_panel
from ethernity.app.desk.panels.rebuild_ending import RebuildStories
from ethernity.app.desk.panels.rebuild_facts import (
    RebuildCount,
    RebuiltContents,
    check_rebuild_folder,
    documents_to_rebuild,
)
from ethernity.app.desk.panels.restore_facts import (
    check_restore_folder,
    chosen_version,
    restore_folder_in,
)
from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.app.desk.widgets.dialogs import TaskScreen
from ethernity.jobs.rebuild import service as rebuild_job
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.restore import service as restore_job
from ethernity.jobs.shared import events as job_events, outputs
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import Phase, report
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.desk import Host, ScreenHost
from tests.support.opened_backup import (
    Checker,
    HeldChecks,
    MadeUp,
    TaskDesk,
    open_backup,
    open_snapshot,
    sheet,
)
from tests.support.runs import NEW_FOLDER, HeldRun
from tests.support.waiting import wait_for_the_test

# What the new backup is made of, when the test doesn't care: 9 pages and a guide of 2.
PAGES: Mapping[DocumentKind, int] = {"backup": 9, "guide": 2, "inventory": 1}
# An old backup with sheets in its folder, and one that has none.
WITH_SHEETS = open_snapshot(sheets=(sheet(1), sheet(2), sheet(3)))
BARE = open_snapshot(by_passphrase=True)

Count = Callable[[RebuildRequest, OpenBackupSnapshot, RebuiltContents | None], RebuildCount]


def made_up_rebuild_count(
    state: RebuildRequest,
    _snapshot: OpenBackupSnapshot,
    _contents: RebuiltContents | None = None,
) -> RebuildCount:
    """What counting finds, made up at once."""

    named = documents_to_rebuild(state).documents
    documents = tuple(replace(document, pages=PAGES[document.kind]) for document in named)
    return RebuildCount(plan=PagePlan(documents=documents, exact=False))


class _ToldElsewhere(RebuildStories):
    """The words of a rebuild, with a new folder that is the same on every machine."""

    def done(self, kind: SuccessKind, result: BackupResult, progress: RunProgress) -> RunStory:
        return replace(RebuildStories.done(self, kind, result, progress), folder=NEW_FOLDER)


class _PictureHost(ScreenHost):
    """Keep the folder shown in a visual test separate from the temporary output."""

    def __init__(self, save_in: Path) -> None:
        super().__init__()
        self.save_in = save_in
        self.animation_level = "none"

    @on(TaskScreen.RunAsked)
    def save_elsewhere(self, message: TaskScreen.RunAsked) -> None:
        job = message.job
        if isinstance(job.state, RebuildRequest):
            job.state.output_dir = self.save_in
            assert isinstance(job.stories, RebuildStories)
            told = _ToldElsewhere(job.stories.made, job.stories.sheets, job.stories.version)
            job = replace(job, stories=told)
        elif isinstance(job.state, restore_job.RestoreRequest):
            job.state.output_path = self.save_in
        else:
            return
        message.job = replace(job, places=(self.save_in,))


_Run = TypeVar("_Run", bound=HeldRun)


class _HeldDesk(TaskDesk, Generic[_Run]):
    run: _Run
    pages: HeldChecks

    async def end(self, *words: str) -> None:
        self.run.release()
        await self.wait_for_ending(*words)

    @asynccontextmanager
    async def holding(self, run: _Run, pages: HeldChecks) -> AsyncIterator[None]:
        self.run, self.pages = run, pages
        try:
            yield
        finally:
            run.release()
            if not self.desk.closed:
                await self.desk.until(lambda: not self.host.busy, "the end of the run")


class RebuildDesk(_HeldDesk[HeldRun]):
    """An opened backup with Rebuild in front, and the run that comes after."""

    @property
    def state(self) -> RebuildRequest:
        return self.host.tasks.rebuild

    async def say_newest(self) -> None:
        """Answer that the last update is among the pages."""
        await self.wait_to_see("question")
        await self.press("n")

    async def look(self, title: str = "Create this new backup?") -> None:
        """Go on to the last look, and wait until the run can be started."""
        await self.review_pages(title)

    async def start(self) -> None:
        await self.look()
        await self.press("enter")
        await self.desk.until(lambda: bool(self.run.states), "the run")


@asynccontextmanager
async def open_rebuild(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    count: Count = made_up_rebuild_count,
    read_contents: Callable[[RebuildRequest], RebuiltContents | None] = lambda _run: None,
    check_folder: Callable[[RebuildRequest, Path], JobIssue | None] = check_rebuild_folder,
    size: tuple[int, int] = (120, 36),
    save_in: Path | None = None,
    host: Host | None = None,
) -> AsyncIterator[RebuildDesk]:
    """Rebuild a made-up backup that lies in ``folder``. Without others it has 3 sheets."""

    host = _PictureHost(save_in) if save_in is not None else host or ScreenHost()
    snapshots = found or (WITH_SHEETS,)
    sheets = 3 if snapshots[-1].sheets else 0
    run, pages = HeldRun(), HeldChecks(at="the pages")
    run.prepare(
        (
            *(DocumentPages(kind=kind, pages=count) for kind, count in PAGES.items()),
            *(DocumentPages(kind="sheet", pages=1, number=n + 1) for n in range(sheets)),
        )
    )
    with (
        mock.patch.multiple(
            rebuild_panel,
            count_rebuild=lambda *args, kept: count(*args),
            read_contents=read_contents,
            check_rebuild_folder=check_folder,
        ),
        mock.patch.multiple(RebuildRequest, assess_source=pages, issues=lambda _state: ()),
        mock.patch.object(rebuild_job, "rebuild", run.play),
    ):
        async with (
            open_backup(
                folder,
                task="rebuild",
                view=RebuildDesk,
                read=MadeUp(*snapshots),
                source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
                size=size,
                host=host,
            ) as desk,
            desk.holding(run, pages),
        ):
            yield desk


class HeldFiles(HeldRun):
    """Pause the real writer at progress reports, or supply one count for large pictures."""

    def __init__(self, snapshot: OpenBackupSnapshot, progress_only: int | None) -> None:
        super().__init__()
        self.verified = True
        self.restored: list[restore_job.RestoreRequest] = []
        self.snapshot = snapshot
        count = max((len(v.files) for v in snapshot.versions), default=0)
        self.progress_only = progress_only
        steps = range(count + 1) if progress_only is None else (progress_only,)
        self._file_points = (*(f"written {i}" for i in steps), "saving")
        self.hold()

    @property
    def points(self) -> tuple[str, ...]:
        return self._file_points

    def _progress(self, event: job_events.Event) -> None:
        if isinstance(event, job_events.FilesWritten):
            self.wait_at(f"written {event.current}")
        report(event)
        if isinstance(event, job_events.FilesWritten) and event.current == event.total:
            self.wait_at("saving")
            for warning in self.warnings:
                report(warning)

    def save(self, state: restore_job.RestoreRequest) -> RestoreResult:
        self.restored.append(state)
        assert state.output_path is not None
        report(Phase.SCAN)
        report(Phase.UNLOCK)
        version = chosen_version(state, self.snapshot)
        assert version is not None
        report(Phase.WRITE)
        if self.progress_only is None:
            with mock.patch.object(outputs, "report", self._progress):
                paths = outputs.write_recovered_outputs(
                    str(state.output_path),
                    [(SimpleNamespace(path=name), bytes(size)) for name, size in version.files],
                    single_entry_output_is_directory=True,
                )
        else:
            # Large pictures need one visible count, even when intermediate reports are throttled.
            total = len(version.files)
            report(job_events.Destination(state.output_path))
            self.wait_at(f"written {self.progress_only}")
            report(job_events.FilesWritten(self.progress_only, total))
            self.wait_at("saving")
            if self.progress_only != total:
                report(job_events.FilesWritten(total, total))
            job_events.emit_finalizing()
            # SaveWatch checks whether the destination is nonempty.
            paths = tuple(state.output_path / name for name, _ in version.files)
            paths[0].parent.mkdir(parents=True)
            paths[0].touch()
        return self.afterwards(
            RestoreResult(
                output_paths=paths,
                trust_basis="internally_consistent" if self.verified else "unauthenticated",
                files=version.files,
            )
        )


class RestoreDesk(_HeldDesk[HeldFiles]):
    """An opened backup with Restore in front, and the run that comes after."""

    @property
    def state(self) -> restore_job.RestoreRequest:
        return self.host.tasks.restore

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


@asynccontextmanager
async def open_restore(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    check: Checker | None = None,
    check_folder: Callable[[Path], JobIssue | None] = check_restore_folder,
    save_in: Path | None = None,
    progress_only: int | None = None,
    host: Host | None = None,
    size: tuple[int, int] = (120, 36),
) -> AsyncIterator[RestoreDesk]:
    """Restore a made-up backup that lies in ``folder``. ``check`` looks at more pages for it."""

    snapshots = found or (open_snapshot(),)
    host = _PictureHost(save_in) if save_in is not None else host or ScreenHost()
    host.animation_level = "none"
    run, pages = HeldFiles(snapshots[-1], progress_only), HeldChecks(at="the pages")
    with (
        mock.patch.object(restore_panel, "check_restore_folder", check_folder),
        mock.patch.multiple(
            restore_job.RestoreRequest, assess_source=pages, issues=lambda _state: ()
        ),
        mock.patch.object(restore_job, "restore", run.save),
    ):
        async with (
            open_backup(
                folder,
                view=RestoreDesk,
                read=MadeUp(*snapshots),
                check=check,
                source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
                size=size,
                host=host,
            ) as desk,
            desk.holding(run, pages),
        ):
            yield desk


@contextmanager
def held_place() -> Iterator[Event]:
    """Hold back finding a place in the folder that the user chose, until the event is set."""

    end = Event()

    def find(chosen: Path) -> Path:
        wait_for_the_test(end, "finding a place in the chosen folder")
        return restore_folder_in(chosen)

    with mock.patch.object(restore_panel, "restore_folder_in", find):
        try:
            yield end
        finally:
            end.set()


__all__ = [
    "BARE",
    "PAGES",
    "RebuildDesk",
    "RestoreDesk",
    "WITH_SHEETS",
    "held_place",
    "made_up_rebuild_count",
    "open_rebuild",
    "open_restore",
]
