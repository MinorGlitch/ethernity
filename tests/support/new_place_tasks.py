"""Rebuild or restore an opened backup on the desk, into a new place.

The pages are made up, and the run waits for the test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import mock

from textual import on

from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.outcome import RunEnding, SuccessKind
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
from ethernity.app.desk.panels.restore_facts import chosen_version, restore_folder_in
from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.app.desk.screens.run import RunScreen
from ethernity.app.desk.widgets.dialogs import TaskScreen
from ethernity.jobs.rebuild import service as rebuild_job
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.restore import service as restore_job
from ethernity.jobs.shared import events as job_events, outputs
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import Phase, report
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.desk import Host
from tests.support.opened_backup import (
    Checker,
    MadeUp,
    OpenedBackup,
    Pages,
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
    *,
    pages: Mapping[DocumentKind, int] = PAGES,
) -> RebuildCount:
    """What counting finds, made up at once."""

    named = documents_to_rebuild(state).documents
    documents = tuple(replace(document, pages=pages[document.kind]) for document in named)
    return RebuildCount(plan=PagePlan(documents=documents, exact=False))


class _ToldElsewhere(RebuildStories):
    """The words of a rebuild, with a new folder that is the same on every machine."""

    def done(self, kind: SuccessKind, result: BackupResult, progress: RunProgress) -> RunStory:
        return replace(RebuildStories.done(self, kind, result, progress), folder=NEW_FOLDER)


class RebuildHost(Host):
    """The desk with a rebuild that waits for the test. Nothing the user has set gets lost.

    With ``save_in`` the PDFs go there, whatever folder is on screen.
    """

    def __init__(
        self, save_in: Path | None = None, clock: Callable[[], float] | None = None
    ) -> None:
        self.pages = Pages()
        self.issues: tuple[TaskIssue, ...] = ()
        self.run_of_pages = HeldRun()
        self.save_in = save_in
        super().__init__(clock)

    @on(TaskScreen.RunAsked)
    def save_elsewhere(self, message: TaskScreen.RunAsked) -> None:
        # The app opens the last look at this job right after it.
        job = message.job
        if self.save_in is None or not isinstance(job.state, RebuildRequest):
            return
        assert isinstance(job.stories, RebuildStories)
        job.state.output_dir = self.save_in
        told = _ToldElsewhere(job.stories.made, job.stories.sheets, job.stories.version)
        message.job = replace(job, stories=told, places=(self.save_in,))


class RebuildDesk(OpenedBackup):
    """An opened backup with Rebuild in front, and the run that comes after."""

    host: RebuildHost

    @property
    def run(self) -> HeldRun:
        return self.host.run_of_pages

    @property
    def state(self) -> RebuildRequest:
        return self.host.tasks.rebuild

    @property
    def pages(self) -> Pages:
        return self.host.pages

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    def refuse(self, words: str) -> None:
        """From now on the last look says that this can't be made, and why."""
        self.host.issues = (TaskIssue(code="REFUSED", message=words, section="source"),)

    async def say_newest(self) -> None:
        """Answer that the last update is among the pages."""
        await self.wait_to_see("question")
        await self.press("n")

    async def look(self, title: str = "Create this new backup?") -> None:
        """Go on to the last look, and wait until the run can be started."""
        await self.wait_to_see("Review pages  r")
        await self.press("r")
        await self.wait_to_see(title, "enter go")

    async def start(self) -> None:
        await self.look()
        await self.press("enter")
        await self.desk.until(lambda: bool(self.run.states), "the run")

    async def end(self, *words: str) -> None:
        """Let the run end, however it does, and wait for words of the ending."""
        self.run.release()
        await self.desk.until(lambda: self.ending is not None, "the ending")
        await self.wait_to_see(*words, "enter go")


@asynccontextmanager
async def open_rebuild(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    count: Count = made_up_rebuild_count,
    read_contents: Callable[[RebuildRequest], RebuiltContents | None] = lambda _run: None,
    check_folder: Callable[[RebuildRequest, Path], TaskIssue | None] = check_rebuild_folder,
    size: tuple[int, int] = (120, 36),
    save_in: Path | None = None,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[RebuildDesk]:
    """Rebuild a made-up backup that lies in ``folder``. Without others it has 3 sheets."""

    host = RebuildHost(save_in, clock)
    if save_in is not None:
        # From the start: a bar that moved once could still be on screen in a picture.
        host.animation_level = "none"
    snapshots = found or (WITH_SHEETS,)
    sheets = 3 if snapshots[-1].sheets else 0
    host.run_of_pages.prepare(
        (
            DocumentPages(kind="backup", pages=PAGES["backup"]),
            DocumentPages(kind="guide", pages=PAGES["guide"]),
            DocumentPages(kind="inventory", pages=PAGES["inventory"]),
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
        mock.patch.multiple(
            RebuildRequest, assess_source=host.pages.look, issues=lambda _state: host.issues
        ),
        mock.patch.object(rebuild_job, "rebuild", host.run_of_pages.play),
    ):
        async with open_backup(
            folder,
            task="rebuild",
            read=MadeUp(*snapshots),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            size=size,
            host=host,
        ) as opened:
            desk = RebuildDesk(opened.desk, host)
            desk.screen = opened.screen
            try:
                yield desk
            finally:
                host.run_of_pages.release()
                if not desk.desk.closed:
                    await desk.desk.until(lambda: not host.busy, "the end of the run")


class HeldFiles(HeldRun):
    """Script the read and unlock phases, then pause the real writer at its progress reports."""

    def __init__(self, snapshot: OpenBackupSnapshot) -> None:
        super().__init__()
        self.verified = True
        self.restored: list[restore_job.RestoreRequest] = []
        self.snapshot = snapshot
        count = max((len(v.files) for v in snapshot.versions), default=0)
        self.points = [*(f"written {i}" for i in range(count + 1)), "saving"]
        self.hold()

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
        with mock.patch.object(outputs, "report", self._progress):
            paths = outputs.write_recovered_outputs(
                str(state.output_path),
                [(SimpleNamespace(path=name), bytes(size)) for name, size in version.files],
                single_entry_output_is_directory=True,
            )
        return self.afterwards(
            RestoreResult(
                output_paths=paths,
                trust_basis="internally_consistent" if self.verified else "unauthenticated",
                files=version.files,
            )
        )


class RestoreHost(Host):
    """The desk with a restore that waits for the test.

    With ``save_in`` the files go there, whatever folder is on screen.
    """

    def __init__(self, snapshot: OpenBackupSnapshot, save_in: Path | None) -> None:
        self.pages = Pages()
        self.run_of_files = HeldFiles(snapshot)
        self.save_in = save_in
        super().__init__()

    @on(TaskScreen.RunAsked)
    def save_elsewhere(self, message: TaskScreen.RunAsked) -> None:
        # The app opens the last look at this job right after it.
        state = message.job.state
        if self.save_in is not None and isinstance(state, restore_job.RestoreRequest):
            state.output_path = self.save_in
            message.job = replace(message.job, places=(self.save_in,))


class RestoreDesk(OpenedBackup):
    """An opened backup with Restore in front, and the run that comes after."""

    host: RestoreHost

    @property
    def run(self) -> HeldFiles:
        return self.host.run_of_files

    @property
    def state(self) -> restore_job.RestoreRequest:
        return self.host.tasks.restore

    @property
    def pages(self) -> Pages:
        return self.host.pages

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


@contextmanager
def made_up_restore(
    save: Callable[[restore_job.RestoreRequest], RestoreResult | BackupResult],
) -> Iterator[None]:
    """The opened backup stands in for real pages and the run can save without reading them."""
    with (
        mock.patch.object(restore_job.RestoreRequest, "issues", return_value=()),
        mock.patch.object(restore_job, "restore", save),
    ):
        yield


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
    host = RestoreHost(snapshots[-1], save_in)
    # A bar that moved once could still be on screen when a picture is taken.
    host.animation_level = "none"
    folder_check = (
        mock.patch.object(restore_panel, "check_restore_folder", check_folder)
        if check_folder is not None
        else nullcontext()
    )
    with (
        folder_check,
        mock.patch.object(restore_job.RestoreRequest, "assess_source", host.pages.look),
        made_up_restore(host.run_of_files.save),
    ):
        async with open_backup(
            folder,
            read=MadeUp(*snapshots),
            check=check,
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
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
    "made_up_restore",
    "open_rebuild",
    "open_restore",
]
