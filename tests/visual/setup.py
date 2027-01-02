"""Stable files, page counts and run outcomes for visual tests."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import mock

from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.job import RunJob, TaskStories
from ethernity.app.desk.execution.outcome import RunFailure, RunResult, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.file_scan import InputMeasure, measure_inputs
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.printing.page_plan import BackupCount, PagePlan, count_backup
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.new_place_tasks import RebuildDesk, RestoreDesk, open_rebuild, open_restore
from tests.support.opened_backup import with_files
from tests.support.runs import NEW_FOLDER, OpenRun, backup_job, held_backup, open_run
from tests.support.samples import ARCHIVE, CHOSEN, FILES, MANY_FILES, UNREADABLE, Size
from tests.support.screens import NewBackup, OpenCheck, made_up_backup_count, open_new_backup
from tests.support.snapshots import Scene, Take

# How many pages the backup and its guide have: about what 57 KB make, and what 350 KB make.
FEW, MANY = (14, 54), (81, 335)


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


def count_pages(state: BackupRequest) -> BackupCount:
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
        problem = JobIssue(code="BACKUP_TOO_LARGE", message=words, section="files")
        return replace(
            count, plan=None, measure=measure, problem=problem, packed_bytes=measure.bytes
        )
    assert count.plan is not None
    main, guide = MANY if measure.files > 20 else FEW
    return replace(
        count,
        measure=measure,
        packed_bytes=measure.bytes,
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
            yield backup


async def select_scan(dialog: OpenCheck, path: Path) -> None:
    """Supply the picker's result directly. UI tests exercise file search and typing."""
    await dialog.wait_to_see("A printed page or a shard")
    await dialog.press("enter")
    await dialog.desk.wait_for_picker("Which scan?")
    dialog.host.screen.dismiss((path,))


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

    def done(self, kind: SuccessKind, result: RunResult, progress: RunProgress) -> RunStory:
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
            try:
                yield run
            finally:
                # A picture of work in progress needs no output PDFs during teardown.
                if run.host.busy:
                    run.host.request_cancel()


# All pictures together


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


# The 8 files in the pictures: 56.8 KB.
PICTURED = {name: size for name, size in FILES.items() if name.startswith(CHOSEN)}


@asynccontextmanager
async def pictured_restore(
    size: tuple[int, int],
    *found: OpenBackupSnapshot,
    refusal: JobIssue | None = None,
    progress_only: int | None = None,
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
            progress_only=progress_only,
            size=size,
        ) as desk:
            yield desk


def unplugged_restore(error: Callable[[Path], Exception]) -> Take:
    """The picture of a restore whose drive is gone right after the files were saved to it."""

    async def take(scene: Scene) -> list[str]:
        async with pictured_restore(scene.size) as desk:

            def unplug(result: RestoreResult) -> RestoreResult:
                drive = result.output_paths[0].parents[2]
                drive.rename(drive.with_name("unplugged"))
                raise error(drive)

            desk.run.afterwards = unplug
            await desk.start()
            await desk.end("Your files may be there")
            return await scene.capture(desk.desk)

    return take
