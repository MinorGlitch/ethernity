"""Add files to an opened backup on the desk, or replace its shards.

The pages are made up, and the run does without a core.
"""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any
from unittest import mock

from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.panels import add as add_panel, replace as replace_panel
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    UpdateFolderCheck,
    check_update_folder,
    measure_update,
    update_documents,
)
from ethernity.app.desk.panels.replace_facts import (
    CountedSheets,
    NewSheets,
    check_new_sheets_folder,
)
from ethernity.app.desk.panels.task import TaskPanel
from ethernity.app.desk.screens.run import RunScreen
from ethernity.app.desk.task_types import TaskModels
from ethernity.jobs.add_files import service as update_job
from ethernity.jobs.add_files.models import PublishedExtensionResult
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.replace import service as replacement
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import (
    Destination,
    DocumentDone,
    PageDrawn,
    Phase,
    emit_finalizing,
    report,
    report_render_page,
)
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.render.errors import RenderValidationError
from tests.support.desk import Host
from tests.support.opened_backup import (
    ID,
    MadeUp,
    OpenedBackup,
    Pages,
    fingerprint_of,
    open_backup,
    open_snapshot,
)
from tests.support.runs import blank_pdf
from tests.support.waiting import wait_for_the_test

# The folder of the update, for a backup whose fingerprint starts with ID.
UPDATE_FOLDER = f"backup-{ID}-update-03"
FINGERPRINT = "5ad07c13e96b4f2288c1d0b7f3a6915e4c7be2190ad86f35b1e47092cd58a3f6"
_PAGES: Mapping[DocumentKind, int] = {"backup": 5, "guide": 2, "sheet": 1}

Measure = Callable[[AddFilesRequest], UpdateCount]
Count = Callable[[AddFilesRequest, OpenBackupSnapshot, UpdateCount], UpdateCount]


def backup_with_updates(updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose fingerprint and number go together, as in a real one."""

    snapshot = open_snapshot(updates, **changes)
    original, *others = snapshot.versions
    original = replace(original, fingerprint=ID + fingerprint_of(0)[len(ID) :])
    return replace(snapshot, versions=(original, *others))


def made_up_update_count(
    state: AddFilesRequest, _snapshot: OpenBackupSnapshot, measured: UpdateCount
) -> UpdateCount:
    """What counting finds, made up at once: 5 pages, a guide of 2, and 1 for each sheet."""

    plan = update_documents(state)
    documents = tuple(replace(document, pages=_PAGES[document.kind]) for document in plan.documents)
    return replace(measured, plan=replace(plan, documents=documents, exact=True))


def _draw(kind: DocumentKind, number: int, total: int) -> None:
    """Report what the core does when it has drawn a PDF and checked it."""

    report(PageDrawn(kind, _PAGES[kind], _PAGES[kind]))
    report(DocumentDone(kind, number, total))


def update_saved_at_once(
    state: AddFilesRequest, folder: Path | None = None
) -> update_job.AddFilesExecutionResult:
    """A run that saves blank PDFs for an update and its sheets.

    ``folder`` is where they are in fact, when the one on screen is on no disk.
    """

    folder = folder or state.output_dir
    assert folder is not None
    report(Destination(folder))
    report(Phase.PREPARE)
    report(Phase.RENDER)
    planned = update_documents(state).documents
    for number, made in enumerate(planned, start=1):
        _draw(made.kind, number, len(planned))
    emit_finalizing()
    folder.mkdir()
    paths = []
    for number, made in enumerate(planned):
        path = folder / f"{number}-{made.kind}.pdf"
        blank_pdf(path, _PAGES[made.kind])
        paths.append(path)
    update, guide, *sheets = paths
    fingerprint = bytes.fromhex(FINGERPRINT)
    return update_job.AddFilesExecutionResult(
        executed=PublishedExtensionResult(
            index=3,
            doc_id=fingerprint[:8],
            doc_hash=fingerprint,
            final_dir=folder,
            qr_document_path=update,
            recovery_document_path=guide,
        ),
        recovery_sheets=update_job.RecoverySheetCreationResult(
            status="created" if sheets else "not_requested",
            paths=tuple(sheets),
        ),
    )


def saved_without_sheets(
    state: AddFilesRequest, folder: Path | None = None, *, drawn: int = 0
) -> update_job.AddFilesExecutionResult:
    """A run that saves the update, and then can't make the new sheets.

    ``drawn`` of them are drawn and checked before that. The core saves all sheets or none.
    """

    sheets = [made for made in update_documents(state).documents if made.kind == "sheet"]
    alone = state.model_copy()
    alone.create_recovery_sheets = False
    made = update_saved_at_once(alone, folder)
    report(Phase.OUTPUT)
    for number in range(1, drawn + 1):
        report(Phase.RENDER)
        _draw("sheet", number, len(sheets))
    return replace(
        made,
        recovery_sheets=update_job.RecoverySheetCreationResult(status="failed", error="no ink"),
    )


def update_refused_at_the_end(state: AddFilesRequest) -> update_job.AddFilesExecutionResult:
    """A run that gets as far as saving, where the disk refuses the folder."""

    report(Phase.PREPARE)
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(state.output_dir))


def unreadable_codes(_state: AddFilesRequest) -> update_job.AddFilesExecutionResult:
    """A run that can't read the codes of a page it has drawn."""

    report(Phase.PREPARE)
    report(Phase.RENDER)
    report_render_page("main", 3, _PAGES["backup"])
    raise RenderValidationError("Page 3: the code can't be read back")


def files_to_add(folder: Path) -> Path:
    """Two files and a folder with two more, 6.5 KB together."""

    new = folder / "records"
    (new / "photos").mkdir(parents=True)
    (new / "photos" / "a.jpg").write_bytes(b"a" * 2_000)
    (new / "photos" / "b.jpg").write_bytes(b"b" * 3_000)
    (new / "insurance.pdf").write_bytes(b"i" * 1_000)
    (new / "keys.txt").write_bytes(b"k" * 500)
    return new


@contextmanager
def held_leaving_out() -> Iterator[Event]:
    """Hold back the work of leaving files out, until the event is set."""

    end, leave_out = Event(), AddFilesRequest.leave_out

    def held(state: AddFilesRequest, paths: Iterable[Path]) -> TaskIssue | None:
        wait_for_the_test(end, "leaving out the files")
        return leave_out(state, paths)

    with mock.patch.object(AddFilesRequest, "leave_out", held):
        try:
            yield end
        finally:
            end.set()


class AddHost(Host):
    """The desk with files that were added before the backup came on screen."""

    def __init__(self, added: Sequence[Path] = ()) -> None:
        self.added = tuple(added)
        super().__init__()

    @property
    def tasks(self) -> TaskModels:
        return self._tasks

    @tasks.setter
    def tasks(self, tasks: TaskModels) -> None:
        folders = [path for path in self.added if path.is_dir()]
        if self.added:
            tasks.add_files.input_dirs = folders
            tasks.add_files.input_paths = [path for path in self.added if path not in folders]
        self._tasks = tasks


class AddDesk(OpenedBackup):
    """An opened backup with Add files in front."""

    pages: Pages

    @property
    def state(self) -> AddFilesRequest:
        return self.host.tasks.add_files

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    async def add(self, *names: str) -> None:
        """Mark files and folders in the picker, which opens beside those that were added last."""

        await self.press("a" if self.state.new_files else "r")
        await self.pick("Add to the backup", *names)

    async def choose(self, question: str, name: str, *, several: bool = False) -> None:
        """Type the name of a file into the picker that is on screen. One for several marks it."""

        await self.wait_for_picker(question)
        await self.press("slash")
        await self.type(name)
        await self.press("enter")
        if several:
            await self.wait_to_see("1 marked")
            await self.press("enter")
        await self.wait_until_gone(question)

    async def say_newest(self) -> None:
        """Answer that no newer update was printed."""

        await self.wait_to_see("Did you ever print")
        await self.press("n")
        await self.wait_to_see("You said")

    async def last_look(self) -> None:
        """Go on to the last look, and wait until the run can be started."""

        await self.wait_to_see("Review pages  r")
        await self.press("r")
        await self.wait_to_see("Create update", "enter go")

    async def run(self, *words: str) -> None:
        """Make the update, and wait for words of the ending."""

        await self.last_look()
        await self.press("enter")
        await self.desk.until(lambda: self.ending is not None, "the ending")
        await self.wait_to_see(*words, "enter go")

    async def options(self) -> None:
        await self.press("m")
        await self.wait_to_see("More options", "esc close")


@asynccontextmanager
async def open_add(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    measure: Measure = measure_update,
    count: Count = made_up_update_count,
    check_folder: Callable[[Path], UpdateFolderCheck] = check_update_folder,
    run: Callable[[AddFilesRequest], update_job.AddFilesExecutionResult] = update_saved_at_once,
    panels: Mapping[Any, Callable[..., TaskPanel]] | None = None,
    added: Sequence[Path] = (),
    animated: bool = True,
    **options: Any,
) -> AsyncIterator[AddDesk]:
    """Add files to a made-up backup that lies in ``folder``.

    ``added`` are files that are there from the start. ``run`` stands in for the core, which would
    find no pages.
    """

    host = AddHost(added)
    if not animated:
        host.animation_level = "none"
    pages = Pages()
    with (
        mock.patch.multiple(
            add_panel,
            measure_update=measure,
            count_update=lambda *args, kept: count(*args),
            check_update_folder=check_folder,
        ),
        mock.patch.object(AddFilesRequest, "assess_source", pages.look),
        mock.patch.multiple(update_job, prepare_review=lambda _state: (), add_files=run),
    ):
        async with open_backup(
            folder,
            task="add_files",
            read=MadeUp(*found or (backup_with_updates(),)),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            panels=panels,
            host=host,
            **options,
        ) as opened:
            # What comes after a run starts with nothing.
            host.added = ()
            desk = AddDesk(opened.desk, host)
            desk.screen, desk.pages = opened.screen, pages
            yield desk


NEW_SHARDS_FOLDER = "replacement-recovery-docs"


def made_up_shard_count(_state: ReplacementRecoveryRequest, sheets: NewSheets) -> CountedSheets:
    """What counting finds for the usual design, made up at once."""
    return CountedSheets(sheets.plan(1))


class HeldShardCount:
    """A count that ends only when the test says so."""

    def __init__(self) -> None:
        self.end = Event()

    def __call__(self, state: ReplacementRecoveryRequest, sheets: NewSheets) -> CountedSheets:
        wait_for_the_test(self.end, "the count")
        return made_up_shard_count(state, sheets)


def shards_saved_at_once(state: ReplacementRecoveryRequest) -> replacement.ReplacementResult:
    """A run that saves three blank PDFs in no time."""
    assert state.output_dir is not None
    state.output_dir.mkdir()
    paths = tuple(state.output_dir / f"shard-{number}.pdf" for number in (1, 2, 3))
    for path in paths:
        blank_pdf(path, 1)
    fingerprint = bytes.fromhex(FINGERPRINT)
    return replacement.ReplacementResult(
        doc_id=fingerprint[:8],
        doc_hash=fingerprint,
        output_dir=state.output_dir,
        shard_paths=paths,
        signing_key_shard_paths=(),
        signing_key_source="embedded signing seed",
    )


def shards_refused_at_the_end(state: ReplacementRecoveryRequest) -> replacement.ReplacementResult:
    """A run that gets as far as saving, where the disk refuses the folder."""
    report(Phase.PREPARE)
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(state.output_dir))


class ReplaceDesk(OpenedBackup):
    """An opened backup with Replace sheets in front."""

    pages: Pages

    @property
    def state(self) -> ReplacementRecoveryRequest:
        return self.host.tasks.replace_recovery_docs

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    async def last_look(self) -> None:
        """Go on to the last look, and wait until the run can be started or refused."""
        await self.wait_to_see("Review pages  r")
        await self.press("r")
        await self.wait_to_see("Go back", "enter go")

    async def options(self) -> None:
        await self.press("m")
        await self.wait_to_see("More options", "esc close")


@asynccontextmanager
async def open_replace(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    answered: bool = True,
    check_folder: Callable[[Path], Any] = check_new_sheets_folder,
    count: Callable[[ReplacementRecoveryRequest, NewSheets], CountedSheets] = made_up_shard_count,
    run: Callable[
        [ReplacementRecoveryRequest], replacement.ReplacementResult
    ] = shards_saved_at_once,
    **options: Any,
) -> AsyncIterator[ReplaceDesk]:
    """Replace the sheets of a made-up backup that lies in ``folder``.

    ``answered`` says that no newer update was printed, which is asked first. ``run`` stands in for
    the core, which would find no pages.
    """

    pages = Pages()
    with (
        mock.patch.multiple(
            replace_panel, count_new_sheets=count, check_new_sheets_folder=check_folder
        ),
        mock.patch.multiple(
            ReplacementRecoveryRequest, assess_source=pages.look, issues=lambda _state: ()
        ),
        mock.patch.object(replacement, "replace_recovery_docs", run),
    ):
        async with open_backup(
            folder,
            task="replace_recovery_docs",
            read=MadeUp(*found or (open_snapshot(),)),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            **options,
        ) as opened:
            desk = ReplaceDesk(opened.desk, opened.host)
            desk.screen, desk.pages = opened.screen, pages
            if answered:
                await desk.wait_to_see("Did you ever print")
                await desk.press("n")
                await desk.wait_to_see("You said")
            yield desk


__all__ = [
    "AddDesk",
    "FINGERPRINT",
    "HeldShardCount",
    "NEW_SHARDS_FOLDER",
    "ReplaceDesk",
    "UPDATE_FOLDER",
    "backup_with_updates",
    "files_to_add",
    "held_leaving_out",
    "made_up_shard_count",
    "made_up_update_count",
    "open_add",
    "open_replace",
    "saved_without_sheets",
    "shards_refused_at_the_end",
    "shards_saved_at_once",
    "unreadable_codes",
    "update_refused_at_the_end",
    "update_saved_at_once",
]
