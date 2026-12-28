"""Rebuild an opened backup on the desk: made-up pages, and a run that waits for the test."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import PrivateAttr
from textual import on

from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.dialogs import TaskScreen
from ethernity.app.desk.rebuild_panel import RebuildPanel
from ethernity.app.desk.run_screen import RunScreen
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.tasks.endings import RunStory
from ethernity.tasks.endings.rebuild import RebuildStories
from ethernity.tasks.models import DocumentKind, TaskExecutionResult, TaskIssue, TaskValidation
from ethernity.tasks.page_plan import DocumentPages, PagePlan
from ethernity.tasks.rebuild import (
    RebuildCount,
    RebuildTaskState,
    RebuiltContents,
    check_rebuild_folder,
    documents_to_rebuild,
)
from ethernity.tasks.run_ending import RunEnding, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from tests.support.desk_dialogs import Host
from tests.support.desk_open import (
    MadeUp,
    OpenedBackup,
    Pages,
    open_backup,
    open_snapshot,
    sheet,
)
from tests.support.desk_pictures import NEW_FOLDER
from tests.support.desk_run import HeldRun
from tests.support.samples import ARCHIVE, Size

# What the new backup is made of, when the test doesn't care: 9 pages and a guide of 2.
PAGES: Mapping[DocumentKind, int] = {"backup": 9, "guide": 2, "inventory": 1}
# An old backup with sheets in its folder, and one that has none.
WITH_SHEETS = open_snapshot(sheets=(sheet(1), sheet(2), sheet(3)))
BARE = open_snapshot(by_passphrase=True)

Count = Callable[[RebuildTaskState, OpenBackupSnapshot, RebuiltContents | None], RebuildCount]


def made_up_rebuild_count(
    state: RebuildTaskState,
    _snapshot: OpenBackupSnapshot,
    _contents: RebuiltContents | None = None,
    *,
    pages: Mapping[DocumentKind, int] = PAGES,
) -> RebuildCount:
    """What counting finds, made up at once."""

    named = documents_to_rebuild(state).documents
    documents = tuple(replace(document, pages=pages[document.kind]) for document in named)
    return RebuildCount(plan=PagePlan(documents=documents, exact=False))


class HeldRebuild(RebuildTaskState):
    """What the user entered to rebuild a backup, which then runs as ``run`` says."""

    _run: HeldRun = PrivateAttr(default_factory=HeldRun)
    _issues: tuple[TaskIssue, ...] = PrivateAttr(default=())
    _pages: Pages = PrivateAttr(default_factory=Pages)

    @property
    def run(self) -> HeldRun:
        return self._run

    @property
    def pages(self) -> Pages:
        return self._pages

    def destination(self) -> Path:
        assert self.output_dir is not None
        return self.output_dir / "backup-new"

    def assess_source(self) -> Any:
        """There are no pages to look at, but the look can fail."""
        self._pages.look()

    def prepare_review(self) -> None:
        """There is nothing to look at."""

    def validate_task(self) -> TaskValidation:
        return TaskValidation(sections=(), issues=self._issues)

    def refuse(self, words: str) -> None:
        self._issues = (TaskIssue(code="REFUSED", message=words, section="source"),)

    def execute(self) -> TaskExecutionResult:
        # The core tells less about a rebuilt backup than about a new one.
        made = self._run.play(self)
        return made.model_copy(update={"documents": ()})


class _ToldElsewhere(RebuildStories):
    """The words of a rebuild, with a new folder that is the same on every machine."""

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        return replace(RebuildStories.done(self, kind, result, progress), folder=NEW_FOLDER)


class RebuildHost(Host):
    """The desk with a rebuild that waits for the test. Nothing the user has set gets lost.

    With ``save_in`` the PDFs go there, whatever folder is on screen.
    """

    def __init__(
        self, save_in: Path | None = None, clock: Callable[[], float] | None = None
    ) -> None:
        self.run_of_pages = HeldRun()
        self.save_in = save_in
        super().__init__(clock)

    @on(TaskScreen.RunAsked)
    def save_elsewhere(self, message: TaskScreen.RunAsked) -> None:
        # The app opens the last look at this job right after it.
        job = message.job
        if self.save_in is None or not isinstance(job.state, HeldRebuild):
            return
        assert isinstance(job.stories, RebuildStories)
        job.state.output_dir = self.save_in
        told = _ToldElsewhere(job.stories.made, job.stories.sheets, job.stories.version)
        message.job = replace(job, stories=told, places=(self.save_in,))

    @property
    def tasks(self) -> TaskModels:
        return self._tasks

    @tasks.setter
    def tasks(self, tasks: TaskModels) -> None:
        if not isinstance(tasks.rebuild, HeldRebuild):
            held = HeldRebuild(**{name: getattr(tasks.rebuild, name) for name in _REBUILD_FIELDS})
            held._run = self.run_of_pages
            tasks = replace(tasks, rebuild=held)
        self._tasks = tasks


_REBUILD_FIELDS = tuple(RebuildTaskState.model_fields)


class RebuildDesk(OpenedBackup):
    """An opened backup with Rebuild in front, and the run that comes after."""

    host: RebuildHost

    @property
    def run(self) -> HeldRun:
        return self.host.run_of_pages

    @property
    def state(self) -> RebuildTaskState:
        return self.host.tasks.rebuild

    @property
    def pages(self) -> Pages:
        assert isinstance(self.state, HeldRebuild)
        return self.state.pages

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    def refuse(self, words: str) -> None:
        """From now on the last look says that this can't be made, and why."""
        assert isinstance(self.state, HeldRebuild)
        self.state.refuse(words)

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
    read_contents: Callable[[RebuildTaskState], RebuiltContents | None] = lambda _run: None,
    check_folder: Callable[[RebuildTaskState, Path], TaskIssue | None] = check_rebuild_folder,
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
    panel = partial(RebuildPanel, count=count, read=read_contents, check_folder=check_folder)
    async with open_backup(
        folder,
        task="rebuild",
        read=MadeUp(*snapshots),
        source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
        panels={"rebuild": panel},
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


@asynccontextmanager
async def pictured_rebuild(size: Size, *found: OpenBackupSnapshot) -> AsyncIterator[RebuildDesk]:
    """The same, with folders on screen that are the same on every machine and on no disk."""

    with TemporaryDirectory() as folder:
        place = Path(folder).resolve()
        async with open_rebuild(
            place,
            *found,
            source=BackupSource("folder", (ARCHIVE / "backup-8d44f129",)),
            check_folder=lambda _state, _folder: None,
            save_in=place,
            size=size,
        ) as desk:
            yield desk


__all__ = [
    "BARE",
    "PAGES",
    "WITH_SHEETS",
    "RebuildDesk",
    "open_rebuild",
    "pictured_rebuild",
    "made_up_rebuild_count",
]
