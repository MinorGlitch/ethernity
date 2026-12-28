"""Add files to an opened backup on the desk, or replace its shards.

The pages are made up, and the run does without a core.
"""

from __future__ import annotations

import errno
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event
from typing import Any
from unittest import mock

from ethernity.app.desk.add_panel import AddPanel
from ethernity.app.desk.app import TaskModels
from ethernity.app.desk.replace_panel import ReplacePanel
from ethernity.app.desk.run_screen import RunScreen
from ethernity.app.desk.task_panel import TaskPanel
from ethernity.render.errors import RenderValidationError
from ethernity.tasks.add_files import (
    AddFilesTaskState,
    UpdateCount,
    UpdateFolderCheck,
    check_update_folder,
    measure_update,
    update_documents,
)
from ethernity.tasks.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.tasks.models import (
    CreatedDocument,
    DocumentKind,
    TaskExecutionResult,
    TaskIssue,
    TaskResultDetail,
    TaskValidation,
)
from ethernity.tasks.replace_recovery_docs import (
    CountedSheets,
    NewSheets,
    ReplaceRecoveryDocsTaskState,
    check_new_sheets_folder,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.workflows.shared.events import (
    emit_event,
    emit_finalizing,
    emit_phase,
    emit_progress,
    report_render_page,
)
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
from tests.support.waiting import wait_for_the_test

# The folder of the update, for a backup whose fingerprint starts with ID.
UPDATE_FOLDER = f"backup-{ID}-update-03"
FINGERPRINT = "5ad07c13e96b4f2288c1d0b7f3a6915e4c7be2190ad86f35b1e47092cd58a3f6"
_PAGES: Mapping[DocumentKind, int] = {"backup": 5, "guide": 2, "sheet": 1}
# What the core calls each document while it draws it, and when it has checked it.
_IN_THE_CORE: Mapping[DocumentKind, tuple[str, str]] = {
    "backup": ("main", "qr_document"),
    "guide": ("recovery", "recovery_document"),
    "sheet": ("shard", "shard_document"),
}

Measure = Callable[[AddFilesTaskState], UpdateCount]
Count = Callable[[AddFilesTaskState, OpenBackupSnapshot, UpdateCount], UpdateCount]


def backup_with_updates(updates: int = 2, **changes: Any) -> OpenBackupSnapshot:
    """An opened backup whose fingerprint and number go together, as in a real one."""

    snapshot = open_snapshot(updates, **changes)
    original, *others = snapshot.versions
    original = replace(original, fingerprint=ID + fingerprint_of(0)[len(ID) :])
    return replace(snapshot, versions=(original, *others))


def made_up_update_count(
    state: AddFilesTaskState, _snapshot: OpenBackupSnapshot, measured: UpdateCount
) -> UpdateCount:
    """What counting finds, made up at once: 5 pages, a guide of 2, and 1 for each sheet."""

    plan = update_documents(state)
    documents = tuple(replace(document, pages=_PAGES[document.kind]) for document in plan.documents)
    return replace(measured, plan=replace(plan, documents=documents, exact=True))


def _draw(kind: DocumentKind, number: int, total: int) -> None:
    """Report what the core does when it has drawn a PDF and checked it."""

    drawn, checked = _IN_THE_CORE[kind]
    report_render_page(drawn, _PAGES[kind], _PAGES[kind])
    emit_progress(
        phase="render",
        current=number,
        total=total,
        unit="documents",
        details={"kind": checked},
    )


def update_saved_at_once(
    state: AddFilesTaskState, folder: Path | None = None
) -> TaskExecutionResult:
    """A run that saves an update and its sheets in no time. No file is a real PDF.

    ``folder`` is where they are in fact, when the one on screen is on no disk.
    """

    folder = folder or state.output_dir
    assert folder is not None
    emit_event("destination", path=str(folder))
    emit_phase(phase="prepare", label="Raw label of the core")
    emit_phase(phase="render", label="Raw label of the core")
    planned = update_documents(state).documents
    for number, made in enumerate(planned, start=1):
        _draw(made.kind, number, len(planned))
    emit_finalizing()
    folder.mkdir()
    documents = tuple(
        CreatedDocument(folder / f"{number}-{made.kind}.pdf", made.kind, _PAGES[made.kind])
        for number, made in enumerate(planned)
    )
    for document in documents:
        document.path.write_bytes(b"pages")
    return TaskExecutionResult(
        status="succeeded",
        message="made",
        output_paths=tuple(document.path for document in documents),
        recovery_check_paths=(documents[0].path,),
        documents=documents,
        details=(TaskResultDetail(key="doc_hash", label="Fingerprint", value=FINGERPRINT),),
    )


def saved_without_sheets(
    state: AddFilesTaskState, folder: Path | None = None, *, drawn: int = 0
) -> TaskExecutionResult:
    """A run that saves the update, and then can't make the new sheets.

    ``drawn`` of them are drawn and checked before that. The core saves all sheets or none.
    """

    sheets = [made for made in update_documents(state).documents if made.kind == "sheet"]
    alone = state.model_copy()
    alone.create_recovery_sheets = False
    made = update_saved_at_once(alone, folder)
    emit_phase(phase="output", label="Raw label of the core")
    for number in range(1, drawn + 1):
        emit_phase(phase="render", label="Raw label of the core")
        _draw("sheet", number, len(sheets))
    error = TaskResultDetail(key="recovery_sheets", label="Shards", value="Not created: no ink")
    return made.model_copy(
        update={"status": "partially_succeeded", "details": (*made.details, error)}
    )


def update_refused_at_the_end(state: AddFilesTaskState) -> TaskExecutionResult:
    """A run that gets as far as saving, where the disk refuses the folder."""

    emit_phase(phase="prepare", label="Raw label of the core")
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(state.output_dir))


def unreadable_codes(_state: AddFilesTaskState) -> TaskExecutionResult:
    """A run that can't read the codes of a page it has drawn."""

    emit_phase(phase="prepare", label="Raw label of the core")
    emit_phase(phase="render", label="Raw label of the core")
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

    end, leave_out = Event(), AddFilesTaskState.leave_out

    def held(state: AddFilesTaskState, paths: Iterable[Path]) -> TaskIssue | None:
        wait_for_the_test(end, "leaving out the files")
        return leave_out(state, paths)

    with mock.patch.object(AddFilesTaskState, "leave_out", held):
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
    def state(self) -> AddFilesTaskState:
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
    run: Callable[[AddFilesTaskState], TaskExecutionResult] = update_saved_at_once,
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
    panel = partial(AddPanel, measure=measure, count=count, check_folder=check_folder)
    state, pages = AddFilesTaskState, Pages()
    with (
        mock.patch.object(state, "assess_source", lambda _state: pages.look()),
        mock.patch.object(state, "prepare_review", lambda _state: None),
        mock.patch.object(state, "validate_task", lambda _state: TaskValidation(sections=())),
        mock.patch.object(state, "execute", lambda state: run(state)),
    ):
        async with open_backup(
            folder,
            task="add_files",
            read=MadeUp(*found or (backup_with_updates(),)),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            panels={"add_files": panel, **(panels or {})},
            host=host,
            **options,
        ) as opened:
            # What comes after a run starts with nothing.
            host.added = ()
            desk = AddDesk(opened.desk, host)
            desk.screen, desk.pages = opened.screen, pages
            yield desk


NEW_SHARDS_FOLDER = "replacement-recovery-docs"


def made_up_shard_count(_state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> CountedSheets:
    """What counting finds for the usual design, made up at once."""
    return CountedSheets(sheets.plan(1))


class HeldShardCount:
    """A count that ends only when the test says so."""

    def __init__(self) -> None:
        self.end = Event()

    def __call__(self, state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> CountedSheets:
        wait_for_the_test(self.end, "the count")
        return made_up_shard_count(state, sheets)


def shards_saved_at_once(state: ReplaceRecoveryDocsTaskState) -> TaskExecutionResult:
    """A run that saves three files in no time. They are no PDFs, so nothing may open them."""
    assert state.output_dir is not None
    state.output_dir.mkdir()
    paths = tuple(state.output_dir / f"shard-{number}.pdf" for number in (1, 2, 3))
    for path in paths:
        path.write_bytes(b"a shard")
    return TaskExecutionResult(
        status="succeeded",
        message="made",
        output_paths=paths,
        documents=tuple(CreatedDocument(path=path, kind="sheet", pages=1) for path in paths),
    )


def shards_refused_at_the_end(state: ReplaceRecoveryDocsTaskState) -> TaskExecutionResult:
    """A run that gets as far as saving, where the disk refuses the folder."""
    emit_phase(phase="prepare", label="Raw label of the core")
    emit_finalizing()
    raise PermissionError(errno.EACCES, "Permission denied", str(state.output_dir))


class ReplaceDesk(OpenedBackup):
    """An opened backup with Replace sheets in front."""

    pages: Pages

    @property
    def state(self) -> ReplaceRecoveryDocsTaskState:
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


class _Panel(ReplacePanel):
    """The panel with what the test gives it to look at the folder and to count."""

    options: dict[str, Any]

    def __init__(self, id: str) -> None:
        super().__init__(id, **self.options)


@asynccontextmanager
async def open_replace(
    folder: Path,
    *found: OpenBackupSnapshot,
    source: BackupSource | None = None,
    answered: bool = True,
    check_folder: Callable[[Path], Any] = check_new_sheets_folder,
    count: Callable[[ReplaceRecoveryDocsTaskState, NewSheets], CountedSheets] = made_up_shard_count,
    run: Callable[[ReplaceRecoveryDocsTaskState], TaskExecutionResult] = shards_saved_at_once,
    **options: Any,
) -> AsyncIterator[ReplaceDesk]:
    """Replace the sheets of a made-up backup that lies in ``folder``.

    ``answered`` says that no newer update was printed, which is asked first. ``run`` stands in for
    the core, which would find no pages.
    """

    given = {"check_folder": check_folder, "count": count}
    panel = type("Panel", (_Panel,), {"options": given})
    state, pages = ReplaceRecoveryDocsTaskState, Pages()
    with (
        mock.patch.object(state, "assess_source", lambda _state: pages.look()),
        mock.patch.object(state, "prepare_review", lambda _state: None, create=True),
        mock.patch.object(state, "validate_task", lambda _state: TaskValidation(sections=())),
        mock.patch.object(state, "execute", run),
    ):
        async with open_backup(
            folder,
            task="replace_recovery_docs",
            read=MadeUp(*found or (open_snapshot(),)),
            source=source or BackupSource("folder", (folder / "backup-8d44f129",)),
            panels={"replace_recovery_docs": panel},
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
