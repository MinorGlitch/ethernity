"""Take pictures of the desk that are the same on every machine, and check that none is left over.

A file ``tests/visual/test_desk_<name>.py`` lists its pictures in ``PICTURES`` and checks each one
with ``check_picture``. The lists are found by the name of the file, so nobody edits a shared one.
"""

from __future__ import annotations

import asyncio
import os
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import mock

from textual.color import Color
from textual.containers import Container
from textual.widget import Widget
from textual.widgets import Input

from ethernity.app.desk.pictures import PrintedPage
from ethernity.app.desk.run_screen import RunJob, TaskStories
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_estimate import BackupEstimate
from ethernity.tasks.endings import RunStory
from ethernity.tasks.file_scan import InputMeasure, format_size, measure_inputs
from ethernity.tasks.models import DocumentKind, TaskExecutionResult, TaskIssue
from ethernity.tasks.page_plan import BackupCount, PagePlan, count_backup
from ethernity.tasks.run_ending import RunFailure, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from tests.support.desk import Desk, Drawing, drawing
from tests.support.desk_backup import (
    HeldBackupCount,
    NewBackup,
    made_up_backup_count,
    open_new_backup,
)
from tests.support.desk_run import FINGERPRINT, OpenRun, backup_job, held_backup, open_run
from tests.support.desk_sampler import stand
from tests.support.samples import (
    ARCHIVE,
    CHOSEN,
    FILES,
    MANY_FILES,
    SECRET,
    UNREADABLE,
    Size,
)
from tests.visual.snapshot_support import assert_svg_snapshot

SNAPSHOTS = Path(__file__).parents[1] / "visual" / "snapshots"
NEW_FOLDER = ARCHIVE / f"backup-{FINGERPRINT[:16]}"

# How many pages the backup and its guide have: about what 57 KB make, and what 350 KB make.
FEW, MANY = (14, 54), (81, 335)


# One picture


@dataclass(frozen=True)
class Picture:
    """A state of the desk at one size. ``take`` opens it, uses it and gives it as SVG."""

    name: str
    size: Size
    take: Callable[[Size], Awaitable[str]]

    @property
    def file(self) -> str:
        return f"{self}.svg"

    def __str__(self) -> str:
        width, height = self.size
        return f"desk-{self.name}-{width}x{height}"


def check_picture(picture: Picture, *, update: bool) -> None:
    """Compare a picture with the one that somebody looked at and accepted."""

    async def take() -> str:
        return await picture.take(picture.size)

    with mock.patch.dict(os.environ, {"COLORTERM": "truecolor", "TERM": "xterm-256color"}):
        os.environ.pop("NO_COLOR", None)
        svg = asyncio.run(take())
    assert SECRET not in svg, "The picture shows a passphrase"
    assert_svg_snapshot(svg, SNAPSHOTS / picture.file, update=update)


async def photograph(desk: Desk, *, at_work: Sequence[str] = ()) -> str:
    """Wait until everything is drawn, and take the picture.

    ``at_work`` names the groups of workers that the test itself holds back.
    """

    await _wait_until_drawn(desk, at_work)
    return desk.app.export_screenshot(title="ethernity", simplify=True)


async def _wait_until_drawn(desk: Desk, at_work: Sequence[str]) -> None:
    app = desk.app
    app.animation_level = "none"
    for field in app.screen.query(Input):
        field.cursor_blink = False
    before = None
    while (now := app.export_screenshot(title="ethernity", simplify=True)) != before:
        before = now
        await desk.until(
            lambda: all(work.is_finished or work.group in at_work for work in app.workers),
            "the desk to finish its work",
        )
        await desk.settle()


# New backup, with real files in a home folder that has no other name than "~"


@contextmanager
def home_with(files: Mapping[str, int]) -> Iterator[Path]:
    """The folder "~/family-records" with these files, by their size."""

    with TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        records = home / "family-records"
        for name, size in files.items():
            path = records / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes(size))
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            yield records


def count_pages(state: BackupTaskState) -> BackupCount:
    """What counting finds, made up at once, so that no change of the pages changes a picture."""

    if not state.marked:
        return made_up_backup_count(state)
    measure = measure_inputs(state.marked)
    if measure.problem is not None:
        return count_backup(state)
    count = made_up_backup_count(state)
    over_by = measure.bytes - count.limit_bytes
    if over_by > 0:
        words = f"{format_size(over_by)} too much."
        problem = TaskIssue(code="BACKUP_TOO_LARGE", message=words, section="files")
        return replace(count, plan=None, measure=measure, problem=problem, over_by=over_by)
    assert count.plan is not None
    main, guide = MANY if measure.files > 20 else FEW
    return replace(
        count,
        measure=measure,
        estimate=BackupEstimate(main, 6 * main, measure.bytes),
        plan=planned(count.plan, main, guide),
    )


def planned(plan: PagePlan, main: int, guide: int) -> PagePlan:
    """The same documents with about as many pages as real ones have."""

    pages: dict[DocumentKind, int] = {"backup": main, "guide": guide, "inventory": 2}
    documents = tuple(
        replace(document, pages=pages.get(document.kind, 1)) for document in plan.documents
    )
    return PagePlan(documents=documents, exact=False)


@asynccontextmanager
async def pictured_backup(
    size: Size,
    *,
    files: Mapping[str, int] = FILES,
    chosen: Sequence[str] = CHOSEN,
    prepare: Callable[[Path], None] | None = None,
    **options: Any,
) -> AsyncIterator[NewBackup]:
    """New backup in "~/family-records". ``prepare`` can change the files before it opens."""

    with home_with(files) as records:
        if prepare is not None:
            prepare(records)
        options = {"count": count_pages} | options
        marked = [records / name for name in chosen]
        async with open_new_backup(records, marked=marked, size=size, **options) as backup:
            try:
                yield backup
            finally:
                if isinstance(options["count"], HeldBackupCount):
                    options["count"].finish_all()


# The run, from its last look to its end


@dataclass(frozen=True)
class _ToldElsewhere:
    """The words of a task, with folders that are the same on every machine.

    The files themselves are in a folder of the test's own.
    """

    stories: TaskStories

    @property
    def marked(self) -> tuple[Path, ...]:
        return self.stories.marked

    @property
    def folder(self) -> Path:
        return self.stories.folder

    @property
    def reports_pdfs(self) -> bool:
        return self.stories.reports_pdfs

    def confirm(self) -> RunStory:
        return replace(self.stories.confirm(), folder=ARCHIVE / "backup-<id>")

    def running(self, progress: RunProgress) -> RunStory:
        return _in_the_new_folder(self.stories.running(progress))

    def stopped(self, progress: RunProgress) -> RunStory:
        return _in_the_new_folder(self.stories.stopped(progress))

    def failed(self, failure: RunFailure, progress: RunProgress) -> RunStory:
        return _in_the_new_folder(self.stories.failed(failure, progress))

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        return _in_the_new_folder(self.stories.done(kind, result, progress))


def _in_the_new_folder(story: RunStory) -> RunStory:
    return story if story.folder is None else replace(story, folder=NEW_FOLDER)


def _files_in_the_run(large: bool) -> list[tuple[str, int]]:
    """The files that the test of the key finds in the backup, the largest first."""

    chosen = {
        name: size
        for name, size in (MANY_FILES if large else FILES).items()
        if large or name.startswith(CHOSEN)
    }
    by_name = ((Path(name).name, size) for name, size in chosen.items())
    return sorted(by_name, key=lambda file: (-file[1], file[0]))


@asynccontextmanager
async def pictured_run(
    size: Size, *, large: bool = False, every_step: bool = False
) -> AsyncIterator[OpenRun]:
    """The last look at a backup of 8 files, or of 299 when it is ``large``.

    With ``every_step`` the run reports each page that it reads back, and each part of the test.
    """

    main, guide = MANY if large else FEW
    measure = InputMeasure(
        files=299 if large else 8,
        bytes=362_500 if large else 58_163,
        problem=None,
        complete=True,
    )

    def job(state: Any) -> RunJob:
        made = backup_job(state)
        plan = planned(made.plan, main, guide)
        # The words come from the same facts as the papers.
        stories = _ToldElsewhere(replace(made.stories, plan=plan, measure=measure))
        files = _files_in_the_run(large)
        return replace(made, plan=plan, stories=stories, folder=ARCHIVE, tested=lambda: files)

    with TemporaryDirectory() as folder:
        records = Path(folder).resolve() / "records"
        unreadable = records / UNREADABLE
        unreadable.parent.mkdir(parents=True)
        unreadable.write_bytes(b"n" * 700)
        state = held_backup(records)
        state.input_paths = [unreadable.parent]
        async with open_run(state, size=size, job=job) as run:
            if every_step:
                run.run.prepare(job(state).plan.documents, needed=2)
            await run.wait_for_look()
            await run.desk.until(lambda: bool(run.papers), "the papers")
            yield run


# All pictures together


def picture_faults(listed: Mapping[str, Sequence[Picture]], snapshots: Path) -> list[str]:
    """What is wrong between the lists of pictures and the files, in words.

    ``listed`` has the pictures of each test file by its name.
    """

    owners = Counter(picture.file for pictures in listed.values() for picture in pictures)
    there = {
        path.name
        for path in snapshots.glob("desk-*.svg")
        if not path.name.endswith(".received.svg")
    }
    empty = (f"{name} lists no picture" for name, pictures in listed.items() if not pictures)
    double = (f"{file} is listed {count} times" for file, count in owners.items() if count > 1)
    missing = (f"{file} is missing" for file in owners.keys() - there)
    ownerless = (f"{file} belongs to no test" for file in there - owners.keys())
    return sorted([*empty, *double, *missing, *ownerless])


# The drawings of papers, without the rest of the screen

# How much of the ink of the page a code has: its light tile, its loose dots and its corners. On a
# page with more than a few codes the dots are fainter.
TILE, DOT, CALM_DOT, CORNER = 0.1, 0.36, 0.22, 0.62
FEW_CODES = 4


def mixed(paper: str, ink: str, part: float) -> str:
    """The colour of the paper with this much of the ink."""
    return Color.parse(paper).blend(Color.parse(ink), part).hex.lower()


def shades(page: PrintedPage) -> tuple[str, str, str]:
    """The colours of the tile, the loose dots and the corners of the codes on a page."""
    paper, ink = page.paper, page.ink
    assert paper is not None and ink is not None
    of_dots = DOT if len(page.codes) <= FEW_CODES else CALM_DOT
    return mixed(paper, ink, TILE), mixed(paper, ink, of_dots), mixed(paper, ink, CORNER)


def draw_together(asked: Sequence[tuple[Widget, Size]], theme: str = "") -> list[Drawing]:
    """Draw widgets in one app, each in a room of its own size. Starting an app takes longest."""

    async def run() -> list[Drawing]:
        for view, (width, height) in asked:
            view.styles.width, view.styles.height = width, height
            view.styles.max_height, view.styles.margin = height, 0
            view.styles.position = "absolute"
        async with stand(Container(*(view for view, _ in asked)), size=(120, 70)) as opened:
            if theme:
                opened.desk.app.theme = theme
                await opened.pilot.pause()
            assert [view.size for view, _ in asked] == [size for _, size in asked]
            return [drawing(view) for view, _ in asked]

    return asyncio.run(run())


__all__ = [
    "CORNER",
    "DOT",
    "FEW_CODES",
    "Picture",
    "SNAPSHOTS",
    "TILE",
    "check_picture",
    "draw_together",
    "mixed",
    "photograph",
    "picture_faults",
    "pictured_backup",
    "pictured_run",
    "shades",
]
