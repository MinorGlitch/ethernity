"""Add files: what goes into the next update of an opened backup, and what is printed for it."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive, var
from textual.widgets import Button, Label, ListItem, ListView

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.execution.recovery_check_requests import older_sheets_of
from ethernity.app.desk.file_rows import FileRow, format_size
from ethernity.app.desk.opening.open_backup import OpenBackup, OpenBackupSnapshot
from ethernity.app.desk.panels.add_choices import (
    sheet_choices,
    sheet_words,
    step_update_choice,
    update_options,
)
from ethernity.app.desk.panels.add_ending import AddFilesStories, SheetsLeftStory
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    UpdateFolderCheck,
    check_update_folder,
    count_update,
    edit_update_files,
    measure_update,
    new_file_rows,
    problem_words,
    update_count_key,
    update_documents,
    update_folder,
    update_name,
    update_problem,
    update_readiness,
    update_rows,
    update_to_run,
)
from ethernity.app.desk.panels.task import OpenedPanel
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import print_choices, step_print_choice
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import ValueList
from ethernity.app.desk.widgets.dialogs import DeskDialog
from ethernity.app.desk.widgets.parts import BarButton, Words, slab_head
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.shared.backup_facts import RECOMMENDED_RECOVERY, SheetQuorum
from ethernity.jobs.shared.file_summary import format_count
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.kept_size import KeptSize

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk

_LOOK = Binding.Group("look", compact=True)
_AS_TEXT = "This backup came as text. Open all its pages together, as files."

LookAtUpdate = Callable[[], UpdateFolderCheck]
_FolderKey = tuple[Path, int | None, int]  # The folder, the opened backup and the visit.


class FileItem(ListItem):
    """A file or folder that is added: its name, and where it is from or how much is in it."""

    row: reactive[FileRow] = reactive(FileRow(key="", name="", folder=False), recompose=True)

    def __init__(self, row: FileRow) -> None:
        super().__init__()
        self.row = row

    def compose(self) -> ComposeResult:
        row = self.row
        about = f"from {Path(row.key).parent.name}/"
        if row.folder and row.problem is None:
            about = "" if row.count is None else format_count(row.count, "file")
        size = "" if row.size is None else format_size(row.size)
        with Horizontal(classes="first-line"):
            yield Label("+" if row.problem is None else "×", classes="sign")
            name = f"{shown_text(row.name)}{'/' if row.folder else ''}"
            yield Label(name, classes="name", markup=False)
        with Horizontal():
            yield Label(shown_text(about), classes="about", markup=False)
            yield Label(row.reason or size, classes="size")

    def watch_row(self, row: FileRow) -> None:
        self.set_class(row.problem is not None, "-wrong")


class NewFiles(ListView):
    """The files and folders to add. One that can't be used is lit once that is found out."""

    BINDINGS = [
        Binding("x", "leave_out", "remove"),
        Binding("up", "cursor_up", "move", group=_LOOK),
        Binding("down", "cursor_down", "move", group=_LOOK),
    ]

    class LeftOut(Message):
        """The user doesn't want to add this file or folder any more."""

        def __init__(self, row: FileRow) -> None:
            super().__init__()
            self.row = row

    rows: reactive[tuple[FileRow, ...]] = reactive(())

    async def watch_rows(self, old: tuple[FileRow, ...], rows: tuple[FileRow, ...]) -> None:
        lit = self.index or 0
        if [row.key for row in old] == [row.key for row in rows] and len(self) == len(rows):
            for item, row in zip(self.query(FileItem), rows, strict=True):
                item.row = row
        else:
            async with self.batch():
                await self.clear()
                await self.extend(FileItem(row) for row in rows)
                self.index = min(lit, len(rows) - 1) if rows else None
        known = {row.key for row in old if row.problem is not None}
        for place, row in enumerate(rows):
            if row.problem is not None and row.key not in known:
                self.index = place
                break

    def action_leave_out(self) -> None:
        if isinstance(item := self.highlighted_child, FileItem):
            self.post_message(self.LeftOut(item.row))


class AddPanel(OpenedPanel[AddFilesRequest]):
    """The files to add, new sheets if the user wants some, and the pages of the update.

    Workers measure the files, count pages and check the folder using a copy of the request.
    """

    NEEDS_COUNT: ClassVar[bool] = True
    OPTIONS_NOTE: ClassVar[str] = "most updates need none of these"
    BINDINGS = [Binding("a", "add", "add")]

    rows: reactive[tuple[FileRow, ...]] = reactive(())
    size_words: reactive[str] = reactive("")
    trouble: reactive[str] = reactive("")

    count_key: var[tuple[str, int] | None] = var(None, init=False)
    count: var[UpdateCount | None] = var(None, init=False)
    folder_key: var[_FolderKey | None] = var(None, init=False)
    folder_check: var[UpdateFolderCheck | None] = var(None, init=False)

    choices: reactive[tuple[ChoiceRow | str, ...]] = reactive(())
    sheet_words: reactive[str] = reactive("")

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id, classes="-empty")
        self._preview = PrintPreview()
        self._kept_size = KeptSize()
        # While the files change, the button has no key.
        self._edits: deque[tuple[tuple[Path, ...], bool]] = deque()

    def compose(self) -> ComposeResult:
        with Vertical(classes="contents"):
            with Vertical(classes="slab files"):
                size = Words(classes="size").data_bind(words=AddPanel.size_words)
                yield slab_head("New files", size)
                yield Label("Choose what the backup gets now.", classes="nothing")
                yield NewFiles(initial_index=None).data_bind(AddPanel.rows)
                yield Words(classes="trouble").data_bind(words=AddPanel.trouble)
                with Horizontal(classes="more"):
                    yield Label("a", classes="letter")
                    yield Button("Add files", classes="first")
                    yield Button("Add more", classes="again")
            with Vertical(classes="slab sheets"):
                yield slab_head("New shards")
                yield ValueList().data_bind(rows=AddPanel.choices)
                yield Words(classes="opens").data_bind(words=AddPanel.sheet_words)
        yield self._preview

    def on_mount(self) -> None:
        self.watch(self, "count", self._show_count, init=False)
        self.watch(self, "count", self.show_bar, init=False)
        self.watch(self, "count", self.review_again, init=False)
        self.watch(self, "folder_check", self.show_bar, init=False)

    def current_request(self) -> AddFilesRequest:
        """The task, also while another one is in front."""

        return self.desk.tasks.add_files

    @property
    def _settings(self) -> SettingsTaskState:
        return self.desk.tasks.settings

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        """The opened backup, if it can get an update."""

        snapshot = self.desk.opened.snapshot
        return snapshot if snapshot is not None and snapshot.why_not("add_files") is None else None

    # What is on screen

    def watch_request(self) -> None:
        state = self.request
        self.choices = sheet_choices(state)
        self.sheet_words = sheet_words(state)
        # Files can change while the user is on another screen.
        self.count_key = (update_count_key(state), self.desk.visit)
        folder = self._folder
        self.folder_key = (
            (folder, self.desk.opened.number, self.desk.visit) if folder is not None else None
        )
        self._show_count()

    def _show_count(self) -> None:
        """Show what is known about the files and the pages."""

        known, state = self.count, self.request
        self.rows = known.rows if known is not None and known.rows else new_file_rows(state)
        self.set_class(not self.rows, "-empty")
        measure = known.measure if known is not None else None
        complete = measure is not None and measure.complete
        self.size_words = format_size(measure.bytes) if measure is not None and complete else ""
        self.trouble = ""
        if known is not None and known.problem is not None and not known.problem_paths:
            self.trouble = problem_words(known.problem.code)[1]
        self._show_documents()

    @property
    def _readiness(self) -> Readiness:
        desk = self.desk
        return update_readiness(self.request, desk.opened, self.count, self.folder_check)

    def show_bar(self) -> None:
        desk = self.desk
        ready = self._readiness
        state, folder = self.request, self._folder
        refusal = ""
        if not state.new_files:
            button = BarButton("Choose files", "r", self.action_add)
        elif ready.way_out is not None and ready.way_out.key == "leave_out":
            button = BarButton(ready.way_out.label, "x", self._leave_out_problems)
        elif ready.way_out is not None:
            refusal = ready.detail or ""
            button = (
                BarButton("Load it first", "r", self._join_pages)
                if self._loadable
                else self.action_button(ready)
            )
        else:
            button = self.action_button(ready)
        if self._edits:
            button = BarButton(button.label)
        self.show_actions(
            ready,
            button=button,
            folder_name=f"{folder.name}/" if folder is not None else "",
            place=folder.parent if folder is not None else None,
            refusal=refusal,
            options=self.option_rows() if desk.opened.source else (),
        )

    # The files

    @on(Button.Pressed)
    def add_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_add()

    def action_add(self) -> None:
        # A backup that is being read again keeps its files, so this works at any time.
        around = self.request.new_files[-1].parent if self.request.new_files else None
        start = around or self.desk.folder
        self.desk.ask(Picker("Add to the backup", several=True, start=start), self._add)

    def _add(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._change_files(paths, include=True)

    @on(NewFiles.LeftOut)
    def leave_out(self, event: NewFiles.LeftOut) -> None:
        event.stop()
        ready = self._readiness
        if ready.way_out is not None and ready.way_out.key == "leave_out":
            # The key does what the loud button says, whatever is lit.
            self._leave_out_problems()
        else:
            self._change_files((Path(event.row.key),), include=False)

    def _leave_out_problems(self) -> None:
        if (known := self.count) is not None:
            self._change_files(known.problem_paths, include=False)

    def _change_files(self, paths: tuple[Path, ...], *, include: bool) -> None:
        self._edits.append((paths, include))
        if len(self._edits) == 1:
            self.show_bar()
            self.store_files()

    @work(group="files", description="Add files or leave them out")
    async def store_files(self) -> None:
        """Apply each edit once in input order. Other choices can change during the read."""
        had_none = not self.request.new_files
        while self._edits:
            changed = self.request.model_copy()
            issue = await asyncio.to_thread(edit_update_files, changed, *self._edits[0])
            self.request.input_paths = changed.input_paths
            self.request.input_dirs = changed.input_dirs
            self._edits.popleft()
            if issue:
                self.desk.tell(issue.message)
        was_here = self.has_focus_within
        if self.desk.tab != self.id:
            return
        self.mutate_reactive(AddPanel.request)
        if had_none and self.request.new_files:
            self.query_one(NewFiles).focus()
        elif was_here and not self.request.new_files:
            # The list goes away with its last file.
            self.query_one(".first", Button).focus()

    # The pages

    def watch_count_key(self) -> None:
        self.set_reactive(AddPanel.count, None)
        self.count_pages(self.request.model_copy(), self._usable, self.desk.opened)

    @work(group="count", exclusive=True, description="Count the pages")
    async def count_pages(
        self, state: AddFilesRequest, snapshot: OpenBackupSnapshot | None, opened: OpenBackup
    ) -> None:
        control = ExecutionControl()
        # How much there is comes first: it takes much less time than the pages.
        measured = await control.run_in_thread(partial(measure_update, state))
        self._take_count(measured)
        if snapshot is None or measured.problem is not None or not state.answered:
            return
        count = replace(measured, problem=update_problem("ADD_FILES_PAGES_NOT_COUNTED"))
        with Attempt():
            async with opened.turn:
                count = await control.run_in_thread(
                    partial(count_update, state, snapshot, measured, kept=self._kept_size)
                )
        self._take_count(count)

    def _take_count(self, count: UpdateCount) -> None:
        if count.is_of(self.request):
            self.count = count

    def _show_documents(self) -> None:
        if (snapshot := self._usable) is not None:
            counting = self._readiness.kind == "counting"
            plan = self.count.plan if self.count is not None else None
            plan = plan or update_documents(self.request)
            self._preview.show_plan(
                update_rows(plan, snapshot, counting=counting),
                plan.documents,
                _drawing(self.request, snapshot, self._settings),
            )

    @on(PrintPreview.Step)
    def change_print(self, event: PrintPreview.Step) -> None:
        with self.edit() as state:
            step_print_choice(state, self._settings, event.field, event.step)

    # The folder

    def watch_folder_key(self, old: _FolderKey | None, key: _FolderKey | None) -> None:
        if key is None:
            self.workers.cancel_group(self, "folder")
            self.folder_check = None
        elif old is None or old[:2] != key[:2] or self.folder_check is not None:
            # A visit during the scan can reuse good pages, even in a refused folder.
            self.folder_check = None
            self.scan_folder(self.desk.opened, key)

    @work(group="folder", exclusive=True, description="Look for an existing update")
    async def scan_folder(self, opened: OpenBackup, requested: _FolderKey) -> None:
        folder, number, _visit = requested
        if opened.number != number:
            # Never start an old scan in a newly opened backup's store.
            return
        control = ExecutionControl()
        look = self._look_at_update(opened, folder)

        async def scan() -> UpdateFolderCheck:
            while True:
                key = self.folder_key
                result = await control.run_in_thread(look)
                if opened.number != number:
                    return result
                if key == self.folder_key:
                    self.folder_check = result
                    return result

        await opened.scan_files(scan)

    def _look_at_update(self, opened: OpenBackup, folder: Path) -> LookAtUpdate:
        """The look at the folder of the update. Pages can't join a backup that was typed."""

        if opened.source is not None and opened.source.takes_files:
            return partial(check_update_folder, folder)
        return partial(check_update_folder, folder, can_load=False)

    @property
    def _folder(self) -> Path | None:
        desk, snapshot = self.desk, self._usable
        if snapshot is None:
            return None
        return update_folder(self.request, snapshot, desk.folder)

    @property
    def _loadable(self) -> tuple[Path, ...]:
        """The pages in the folder of the update, if they can join the opened backup."""

        check = self.folder_check
        source = self.desk.opened.source
        return (
            check.pages if check is not None and source is not None and source.takes_files else ()
        )

    def _take_folder(self, check: UpdateFolderCheck) -> None:
        # The final check supersedes any background scan still running.
        self.workers.cancel_group(self, "folder")
        self.folder_check = check

    def change_folder(self) -> None:
        if (folder := self._folder) is not None:
            question = "Save the update in"
            self.desk.ask(Picker(question, takes="folders", chosen=folder.parent), self._save_in)

    def _save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths and (folder := self._folder) is not None:
            with self.edit() as state:
                state.output_dir = paths[0] / folder.name

    # The options

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        return update_options(self.request, self.desk.opened, self._settings)

    def step_option(self, key: str, step: int) -> JobIssue | None:
        with self.edit() as state:
            return step_update_choice(state, self.desk.opened, key, step, self._settings)

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        if key != "base_dir":
            return super().ask_option(key)
        files = self.request.new_files
        return Picker(
            "Keep paths from",
            takes="folders",
            start=files[0].parent if files else self.desk.folder,
            chosen=self.request.base_dir,
            nothing="Automatic",
        )

    def store_option(self, key: str, paths: tuple[Path, ...]) -> JobIssue | None:
        if key != "base_dir":
            return super().store_option(key, paths)
        with self.edit() as state:
            state.base_dir = paths[0] if paths else None
        return None

    # The run

    def _join_pages(self) -> None:
        if pages := self._loadable:
            self.desk.opened.add_pages(pages)
            self.post_message(self.BackupChanged())

    async def last_look(self) -> RunJob | None:
        desk = self.desk
        state, settings = self.request.model_copy(), self._settings
        snapshot, folder, known = self._usable, self._folder, self.count
        if snapshot is None or folder is None or known is None:
            return None
        look = desk.opened.keeping_scans(self._look_at_update(desk.opened, folder))
        run = await self.look_once_more(
            look, self._take_folder, partial(update_to_run, state, snapshot, folder)
        )
        if run is None:
            return None
        return add_files_job(run, snapshot, folder, known, desk, settings)

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()
        elif act == "larger_codes":
            self.more_options()
        elif act == "only_sheets" and isinstance(ending.story, SheetsLeftStory):
            self._make_only_sheets(ending, ending.story.sheets)

    def _make_only_sheets(self, ending: RunEnding, sheets: SheetQuorum) -> None:
        """Load the new update, and go to Replace sheets with as many sheets as were asked for.

        The app has emptied Add files by now. So all of this comes from the ending.
        """

        desk, result = self.desk, ending.result
        if not isinstance(result, AddFilesExecutionResult) or desk.opened.source is None:
            return
        if not desk.opened.source.takes_files:
            self.desk.tell(_AS_TEXT)
            return
        desk.opened.add_pages(result.recovery_check_paths)
        # The next question answers itself: this update was made just now.
        desk.opened.expect_newest(result.doc_hash)
        desk.tasks.replace_recovery_docs.set_recovery_quorum(sheets.required, sheets.total)
        self.post_message(self.TaskAsked("replace_recovery_docs"))


def add_files_job(
    run: AddFilesRequest,
    snapshot: OpenBackupSnapshot,
    folder: Path,
    count: UpdateCount,
    desk: OpenDesk,
    settings: SettingsTaskState,
) -> RunJob:
    """What the run screen needs to look at this update once more and to make it."""

    return RunJob(
        task="add_files",
        folder=desk.folder,
        state=run,
        stories=AddFilesStories.of(run, snapshot, count, desk.opened.newest_answer),
        secrets=(run.inputs.passphrase,),
        plan=count.plan or update_documents(run),
        draw=_drawing(run, snapshot, settings),
        told=frozenset({"ADD_FILES_STALE_SOURCE_ACCEPTED"}),
        names={"backup": update_name(snapshot)},
        places=(folder,),
        new_sheets=run.create_recovery_sheets,
        here=desk.here,
        needed=0 if run.new_sheets is None else run.new_sheets.required,
        older_sheets=older_sheets_of(run, snapshot),
    )


def _drawing(
    state: AddFilesRequest, snapshot: OpenBackupSnapshot, settings: SettingsTaskState
) -> DrawPage:
    """What draws a PDF of this update, with the design and the paper of now."""

    design, paper_size = print_choices(state, settings)
    number = snapshot.newest.index + 1 if snapshot.newest is not None else None
    quorum = state.new_sheets
    if quorum is None and (older := older_sheets_of(state, snapshot)) is not None:
        quorum = SheetQuorum(required=older.needed, total=older.total)
    quorum = quorum or RECOMMENDED_RECOVERY
    return DrawPage(
        design,
        paper_size,
        "add_files",
        recovery=quorum,
        signing=quorum,
        update_number=number,
        backup_id=snapshot.backup_id,
    )


__all__ = ["AddPanel", "FileItem", "add_files_job"]
