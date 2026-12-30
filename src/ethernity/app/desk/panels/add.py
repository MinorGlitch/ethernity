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
from textual.reactive import reactive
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
from ethernity.app.desk.panels.task import TaskPanel
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import print_choices, step_print_choice
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import PagePlan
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
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.kept_size import KeptSize

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk

_LOOK = Binding.Group("look", compact=True)
_AS_TEXT = "This backup came as text. Open all its pages together, as files."

LookAtUpdate = Callable[[], UpdateFolderCheck]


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


class AddPanel(TaskPanel):
    """The files to add, new sheets if the user wants some, and the pages of the update.

    Workers measure the files, count pages and check the folder using a copy of the request.
    """

    NEEDS_COUNT: ClassVar[bool] = True
    OPTIONS_NOTE: ClassVar[str] = "most updates need none of these"
    BINDINGS = [Binding("a", "add", "add")]

    rows: reactive[tuple[FileRow, ...]] = reactive(())
    size_words: reactive[str] = reactive("")
    trouble: reactive[str] = reactive("")

    choices: reactive[tuple[ChoiceRow | str, ...]] = reactive(())
    sheet_words: reactive[str] = reactive("")

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id, classes="-empty")
        self._preview = PrintPreview()
        self._count_key: tuple[str, int] | None = None
        self._kept_size = KeptSize()
        # What the workers were asked last, and what they found.
        self._count: UpdateCount | None = None
        self._folder_check: UpdateFolderCheck | None = None
        # While the files change, the button has no key.
        self._edits: deque[Callable[[AddFilesRequest], TaskIssue | None]] = deque()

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

    @property
    def _state(self) -> AddFilesRequest:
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

    @property
    def _known(self) -> UpdateCount | None:
        """What was found out about the update as it is now."""

        return self._count if self._count is not None and self._count.is_of(self._state) else None

    # What is on screen

    def show_inputs(self) -> None:
        state = self._state
        self.choices = sheet_choices(state)
        self.sheet_words = sheet_words(state)
        self._count_again()
        if (folder := self._folder) is not None:
            opened = self.desk.opened
            self.look_at_folder(
                # The scans are kept for one opened backup, and only that one can load them.
                (folder, opened.number),
                self._look_at_update(opened, folder),
                self._take_folder,
                around=opened.keeping_scans,
            )
        self._show_count()

    def _look_at_update(self, opened: OpenBackup, folder: Path) -> LookAtUpdate:
        """The look at the folder of the update. Pages can't join a backup that was typed."""

        if opened.source is not None and opened.source.takes_files:
            return partial(check_update_folder, folder)
        return partial(check_update_folder, folder, can_load=False)

    def _show_count(self) -> None:
        """Show what is known about the files and the pages."""

        known, state = self._known, self._state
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
        return update_readiness(self._state, desk.opened, self._known, self._folder_check)

    def show_bar(self) -> None:
        desk = self.desk
        ready = self._readiness
        state, folder = self._state, self._folder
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
        around = self._state.new_files[-1].parent if self._state.new_files else None
        start = around or self.desk.folder
        self.desk.ask(Picker("Add to the backup", several=True, start=start), self._add)

    def _add(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._change_files(partial(AddFilesRequest.add_new_files, paths=paths))

    @on(NewFiles.LeftOut)
    def leave_out(self, event: NewFiles.LeftOut) -> None:
        event.stop()
        ready = self._readiness
        if ready.way_out is not None and ready.way_out.key == "leave_out":
            # The key does what the loud button says, whatever is lit.
            self._leave_out_problems()
        else:
            self._change_files(partial(AddFilesRequest.leave_out, paths=(Path(event.row.key),)))

    def _leave_out_problems(self) -> None:
        if (known := self._known) is not None:
            self._change_files(partial(AddFilesRequest.leave_out, paths=known.problem_paths))

    def _change_files(self, change: Callable[[AddFilesRequest], TaskIssue | None]) -> None:
        self._edits.append(change)
        if len(self._edits) == 1:
            self.show_bar()
            self.store_files()

    @work(group="files", description="Add files or leave them out")
    async def store_files(self) -> None:
        """Apply each edit once in input order. Other choices can change during the read."""
        had_none = not self._state.new_files
        while self._edits:
            changed = self._state.model_copy()
            issue = await asyncio.to_thread(self._edits[0], changed)
            self._state.input_paths = changed.input_paths
            self._state.input_dirs = changed.input_dirs
            self._edits.popleft()
            if issue:
                self.desk.tell(issue.message)
        was_here = self.has_focus_within
        self.show_task()
        if self.desk.tab != self.id:
            return
        if had_none and self._state.new_files:
            self.query_one(NewFiles).focus()
        elif was_here and not self._state.new_files:
            # The list goes away with its last file.
            self.query_one(".first", Button).focus()

    # The sheets

    # The pages

    def _count_again(self) -> None:
        desk = self.desk
        # The files can have changed when the user comes back from another screen.
        state = self._state
        key = (update_count_key(state), desk.visit)
        if key != self._count_key:
            self._count = None
            self._count_key = key
            self.count_pages(state.model_copy(), self._usable, desk.opened)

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
        if count.is_of(self._state):
            self._count = count
            self._show_count()
            self.show_bar()
            self.review_again()

    @property
    def _plan(self) -> PagePlan:
        known = self._known
        plan = known.plan if known is not None else None
        return plan or update_documents(self._state)

    def _show_documents(self) -> None:
        if (snapshot := self._usable) is not None:
            readiness = self._readiness
            counting = readiness.kind == "counting"
            state, settings, plan = self._state, self._settings, self._plan
            self._preview.show_plan(
                update_rows(plan, snapshot, counting=counting),
                plan.documents,
                _drawing(state, snapshot, settings),
            )

    @on(PrintPreview.Step)
    def change_print(self, event: PrintPreview.Step) -> None:
        step_print_choice(self._state, self._settings, event.field, event.step)
        self.show_task()

    # The folder

    @property
    def _folder(self) -> Path | None:
        desk, snapshot = self.desk, self._usable
        if snapshot is None:
            return None
        return update_folder(self._state, snapshot, desk.folder)

    @property
    def _loadable(self) -> tuple[Path, ...]:
        """The pages in the folder of the update, if they can join the opened backup."""

        check = self._folder_check
        source = self.desk.opened.source
        return (
            check.pages if check is not None and source is not None and source.takes_files else ()
        )

    def _take_folder(self, check: UpdateFolderCheck | None) -> None:
        self._folder_check = check
        self.show_bar()

    def change_folder(self) -> None:
        if (folder := self._folder) is not None:
            question = "Save the update in"
            self.desk.ask(Picker(question, takes="folders", chosen=folder.parent), self._save_in)

    def _save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths and (folder := self._folder) is not None:
            self._state.output_dir = paths[0] / folder.name
            self.show_task()

    # The options

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        return update_options(self._state, self.desk.opened, self._settings)

    def step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = step_update_choice(self._state, self.desk.opened, key, step, self._settings)
        self.show_task()
        return issue

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        if key != "base_dir":
            return super().ask_option(key)
        files = self._state.new_files
        return Picker(
            "Keep paths from",
            takes="folders",
            start=files[0].parent if files else self.desk.folder,
            chosen=self._state.base_dir,
            nothing="Automatic",
        )

    def store_option(self, key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        if key != "base_dir":
            return super().store_option(key, paths)
        self._state.base_dir = paths[0] if paths else None
        self.show_task()
        return None

    # The run

    def _join_pages(self) -> None:
        if pages := self._loadable:
            self.desk.opened.add_pages(pages)
            self.post_message(self.BackupChanged())

    async def last_look(self) -> RunJob | None:
        desk = self.desk
        state, settings = self._state.model_copy(), self._settings
        snapshot, folder, known = self._usable, self._folder, self._known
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
        secrets=(run.passphrase,),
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
