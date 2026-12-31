"""Take pictures of the desk that are the same on every machine, and check that none is left over.

A file ``tests/visual/test_desk_<name>.py`` lists its pictures in ``PICTURES`` and checks each one
with ``check_picture``: it compares an SVG screenshot with the one that was looked at and accepted.
The lists are found by the name of the file, so nobody edits a shared one.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import mock

from textual.widgets import Input

from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.job import RunJob, TaskStories
from ethernity.app.desk.execution.outcome import RunFailure, RunResult, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.file_rows import format_size
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.printing.page_plan import BackupCount, PagePlan, count_backup
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_scan import InputMeasure, measure_inputs
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.recovery.service import RestoreResult
from tests.support.desk import Desk
from tests.support.new_place_tasks import RebuildDesk, RestoreDesk, open_rebuild, open_restore
from tests.support.opened_backup import with_files
from tests.support.runs import NEW_FOLDER, OpenRun, backup_job, held_backup, open_run
from tests.support.samples import ARCHIVE, CHOSEN, FILES, MANY_FILES, SECRET, UNREADABLE, Size
from tests.support.screens import NewBackup, made_up_backup_count, open_new_backup
from tests.support.waiting import PATIENCE


def assert_svg_snapshot(
    actual_svg: str,
    baseline_path: Path,
    *,
    update: bool,
) -> None:
    """Compare an SVG exactly, leaving a viewable received file when it differs."""

    actual_svg = _normalize_svg(actual_svg)
    received_path = baseline_path.with_name(f"{baseline_path.stem}.received.svg")

    if update:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(actual_svg, encoding="utf-8")
        received_path.unlink(missing_ok=True)
        return

    if not baseline_path.exists():
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        received_path.write_text(actual_svg, encoding="utf-8")
        raise AssertionError(
            f"Missing TUI SVG baseline: {baseline_path}\n"
            f"Review the received render at {received_path}, then run this test with "
            "--update-tui-snapshots."
        )

    expected_svg = _normalize_svg(baseline_path.read_text(encoding="utf-8"))
    if actual_svg == expected_svg:
        received_path.unlink(missing_ok=True)
        return

    received_path.write_text(actual_svg, encoding="utf-8")
    expected_digest = hashlib.sha256(expected_svg.encode()).hexdigest()[:12]
    actual_digest = hashlib.sha256(actual_svg.encode()).hexdigest()[:12]
    mismatch = _first_mismatch(expected_svg, actual_svg)
    raise AssertionError(
        f"TUI SVG changed at {mismatch}.\n"
        f"Expected {expected_digest}; received {actual_digest}.\n"
        f"Compare {received_path} with {baseline_path}. If the render is intentional and has "
        "been reviewed, rerun with --update-tui-snapshots."
    )


def _normalize_svg(svg: str) -> str:
    svg = svg.replace("\r\n", "\n")
    svg = re.sub(r"\bterminal-\d+-([\w-]+)", r"terminal-\1", svg)
    svg = re.sub(r"[ \t]+$", "", svg, flags=re.MULTILINE)
    return svg.rstrip() + "\n"


def _first_mismatch(expected: str, actual: str) -> str:
    for index, (expected_character, actual_character) in enumerate(
        zip(expected, actual, strict=False)
    ):
        if expected_character != actual_character:
            line = expected.count("\n", 0, index) + 1
            line_start = expected.rfind("\n", 0, index) + 1
            return f"line {line}, column {index - line_start + 1}"
    return f"byte {min(len(expected), len(actual)) + 1}"


SNAPSHOTS = Path(__file__).parents[1] / "visual" / "snapshots"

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

    app = desk.app
    app.animation_level = "none"
    for field in app.screen.query(Input):
        field.cursor_blink = False

    before = ""
    now = ""
    try:
        async with asyncio.timeout(PATIENCE):
            while True:
                await desk.until(
                    lambda: all(work.is_finished or work.group in at_work for work in app.workers),
                    "the desk to finish its work",
                )
                await desk.settle()
                before, now = now, app.export_screenshot(title="ethernity", simplify=True)
                if now == before:
                    return now
    except TimeoutError:
        busy = [w.group for w in app.workers if not w.is_finished]
        at = next(
            (i for i, (a, b) in enumerate(zip(before, now, strict=False)) if a != b),
            min(len(before), len(now)),
        )
        raise AssertionError(
            f"Unstable screenshot after {PATIENCE}s, workers {busy}, first SVG difference at {at}"
        ) from None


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
        problem = TaskIssue(code="BACKUP_TOO_LARGE", message=words, section="files")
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


def unplugged_restore(error: Callable[[Path], Exception]) -> Callable[[Size], Awaitable[str]]:
    """The picture of a restore whose drive is gone right after the files were saved to it."""

    async def take(size: Size) -> str:
        async with pictured_restore(size) as desk:

            def unplug(result: RestoreResult) -> RestoreResult:
                drive = result.output_paths[0].parents[2]
                drive.rename(drive.with_name("unplugged"))
                raise error(drive)

            desk.run.afterwards = unplug
            await desk.start()
            await desk.end("Your files may be there")
            return await photograph(desk.desk)

    return take


__all__ = [
    "PICTURED",
    "Picture",
    "SNAPSHOTS",
    "assert_svg_snapshot",
    "check_picture",
    "photograph",
    "picture_faults",
    "pictured_backup",
    "pictured_rebuild",
    "pictured_restore",
    "pictured_run",
    "unplugged_restore",
]
