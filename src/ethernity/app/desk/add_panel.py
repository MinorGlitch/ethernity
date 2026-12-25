"""Add files: what goes into the next update of an opened backup, and what is printed for it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import ClassVar

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Label, ListItem, ListView

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import ValueList, ValueRow
from ethernity.app.desk.dialogs import DeskDialog, OptionsDialog, TaskScreen
from ethernity.app.desk.parts import PanelDocuments, Words, slab_head
from ethernity.app.desk.picker import Picker
from ethernity.app.desk.pictures import Document
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.desk.task_panel import BarFacts, DeskFacts, PrintingPanel
from ethernity.core.execution_control import ExecutionControl
from ethernity.page_sizes import paper_size_display_name
from ethernity.render.types import ShardPosition
from ethernity.tasks.add_files import (
    AddFilesTaskState,
    UpdateCount,
    UpdateFolderCheck,
    check_update_folder,
    count_update,
    measure_update,
    new_file_rows,
    print_choices,
    problem_words,
    step_print_choice,
    step_update_choice,
    update_count_key,
    update_documents,
    update_folder,
    update_name,
    update_options,
    update_problem,
    update_readiness,
    update_rows,
    update_to_run,
)
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.backup_files import (
    describe_backup_files,
    mark_backup_files,
)
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.endings.add_files import AddFilesStories, SheetsLeftStory
from ethernity.tasks.file_scan import FileRow, FolderListing, format_size, list_folder
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.open_backup import OpenBackup, OpenBackupSnapshot
from ethernity.tasks.page_plan import DocumentPages, PagePlan
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.replace_recovery_docs import ReplaceRecoveryDocsTaskState
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_types import require_state

# What stands on a page that is too narrow for its title.
_SHORT_NAMES: dict[DocumentKind, str] = {"backup": "UPDATE", "guide": "RECOVERY", "sheet": "SHARD"}
_LOOK = Binding.Group("look", compact=True)
_AS_TEXT = "This backup came as text. Open all its pages together, as files."

MeasureFiles = Callable[[AddFilesTaskState], UpdateCount]
CountPages = Callable[[AddFilesTaskState, OpenBackupSnapshot, UpdateCount], UpdateCount]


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
            yield Label(row.problem or size, classes="size")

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


class AddPanel(PrintingPanel):
    """The files to add, new sheets if the user wants some, and the pages of the update.

    What takes time runs beside the UI, with a copy of the task: ``measure`` looks at the files,
    ``count`` makes the update in memory to count its pages, and ``check_folder`` looks at the
    folder that it is saved in.
    """

    HAS_OPTIONS: ClassVar[bool] = True
    BINDINGS = [Binding("a", "add", "add")]

    rows: reactive[tuple[FileRow, ...]] = reactive(())
    size_words: reactive[str] = reactive("")
    trouble: reactive[str] = reactive("")

    choices: reactive[tuple[ChoiceRow | str, ...]] = reactive(())
    sheet_words: reactive[str] = reactive("")

    def __init__(
        self,
        id: str | None = None,
        *,
        measure: MeasureFiles = measure_update,
        count: CountPages = count_update,
        check_folder: Callable[[Path], UpdateFolderCheck] = check_update_folder,
    ) -> None:
        super().__init__(id=id, classes="-empty")
        self._measure, self._count_pages = measure, count
        self._check_folder = check_folder
        self._options: OptionsDialog | None = None
        # What the workers were asked last, and what they found.
        self._counting: object = None
        self._count: UpdateCount | None = None
        self._looking_at: object = None
        self._folder_check: UpdateFolderCheck | None = None
        self._changes_on_the_way = 0
        self._visit = 0
        self._passed_on = False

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
                yield slab_head("New sheets")
                yield ValueList().data_bind(rows=AddPanel.choices)
                yield Words(classes="opens").data_bind(words=AddPanel.sheet_words)
        yield self.prints(PanelDocuments())

    @property
    def _state(self) -> AddFilesTaskState:
        """The task, also while another one is in front."""

        assert self.facts is not None
        return require_state(self.facts.read_states()["add_files"], AddFilesTaskState)

    @property
    def _settings(self) -> SettingsTaskState:
        assert self.facts is not None
        return require_state(self.facts.read_states()["settings"], SettingsTaskState)

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        """The opened backup, if it can get an update."""

        snapshot = self.facts.snapshot if self.facts is not None else None
        return snapshot if snapshot is not None and snapshot.why_not("add_files") is None else None

    @property
    def _known(self) -> UpdateCount | None:
        """What was found out about the update as it is now."""

        return self._count if self._count is not None and self._count.is_of(self._state) else None

    # What is on screen

    def show_task(self) -> None:
        """Show the task as it is now, and start what has to be found out about it."""

        if (facts := self.facts) is None:
            return
        if facts.visit != self._visit:
            # The disk can have changed since the user went on from here.
            self._visit, self._passed_on = facts.visit, False
            self._counting = self._looking_at = None
        state = self._state
        design, paper_size = print_choices(state, self._settings)
        self.design_words = design.title()
        self.paper_words = paper_size_display_name(paper_size)
        self.choices = state.sheet_choices()
        self.sheet_words = state.sheet_words()
        if self._options is not None:
            # A file that was chosen in there is looked at after the choice.
            self._options.rows = self._option_rows()
        self._count_again()
        self._look_at_the_folder_again()
        self._show_count()

    def _after(self, issue: TaskIssue | None) -> None:
        """Show what a choice has changed, and why it was refused."""

        if issue is not None:
            self.tell(issue.message)
        self.show_task()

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
        self._show_bar()

    @property
    def _readiness(self) -> Readiness | None:
        facts = self.facts
        if facts is None:
            return None
        return update_readiness(self._state, facts.opened, self._known, self._folder_check)

    def _show_bar(self) -> None:
        facts = self.facts
        if facts is None or facts.task != self.id or (ready := self._readiness) is None:
            return
        state, folder = self._state, self._folder
        button, letter = "Review pages", "" if ready.blocks else "r"
        refusal = ""
        if not state.new_files:
            button, letter = "Choose files", "r"
        elif ready.way_out is not None and ready.way_out.key == "leave_out":
            button, letter = ready.way_out.label, "x"
        elif ready.way_out is not None:
            refusal = ready.detail or ""
            button, letter = (
                ("Load it first", "r") if self._loadable else (ready.way_out.label, "w")
            )
        elif ready.kind == "counting":
            button, letter = "Counting pages", ""
        if self._changes_on_the_way:
            letter = ""
        changed = [row for row in self._option_rows() if row.changed] if facts.source else []
        named = changed[0] if len(changed) == 1 else None
        self.bar = BarFacts(
            button=button,
            letter=letter,
            readiness=ready,
            way_out=ready.way_out is not None,
            folder_name=f"{folder.name}/" if folder is not None else "",
            place=folder.parent if folder is not None else None,
            refusal=refusal,
            changed=named.label if named else f"{len(changed)} changed options" if changed else "",
            value=named.value if named else "",
        )

    # The files

    @on(Button.Pressed)
    def add_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_add()

    @property
    def offers_add(self) -> bool:
        return True

    def add(self) -> None:
        self.action_add()

    def action_add(self) -> None:
        # A backup that is being read again keeps its files, so this works at any time.
        around = self._state.new_files[-1].parent if self._state.new_files else None
        start = around or (self.facts.folder if self.facts is not None else None)
        self.ask(Picker("Add to the backup", several=True, start=start), self._add)

    def _add(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._change_files(partial(AddFilesTaskState.add_new_files, paths=paths))

    @on(NewFiles.LeftOut)
    def leave_out(self, event: NewFiles.LeftOut) -> None:
        event.stop()
        if self._way_out_is("leave_out"):
            # The key does what the loud button says, whatever is lit.
            self._leave_out_problems()
        else:
            self._change_files(partial(AddFilesTaskState.leave_out, paths=(Path(event.row.key),)))

    def _leave_out_problems(self) -> None:
        if (known := self._known) is not None:
            self._change_files(partial(AddFilesTaskState.leave_out, paths=known.problem_paths))

    def _way_out_is(self, key: str) -> bool:
        way_out = self.bar.readiness.way_out if self.bar.readiness is not None else None
        return way_out is not None and way_out.key == key

    def _change_files(self, change: Callable[[AddFilesTaskState], TaskIssue | None]) -> None:
        self._changes_on_the_way += 1
        self._show_bar()
        self.store_files(change)

    @work(group="files", description="Add files or leave them out")
    async def store_files(self, change: Callable[[AddFilesTaskState], TaskIssue | None]) -> None:
        # It looks at the disk, so it works on a copy. The files can change meanwhile.
        while True:
            before = self._state.new_files
            changed = self._state.model_copy()
            issue = await asyncio.to_thread(change, changed)
            if self._state.new_files == before:
                break
        had_none, was_here = not before, self.has_focus_within
        self._state.input_paths = changed.input_paths
        self._state.input_dirs = changed.input_dirs
        self._changes_on_the_way -= 1
        self._after(issue)
        if had_none and changed.new_files:
            self.query_one(NewFiles).focus()
        elif was_here and not changed.new_files:
            # The list goes away with its last file.
            self.query_one(".first", Button).focus()

    # The sheets

    @on(ValueRow.Changed)
    def change_sheets(self, event: ValueRow.Changed) -> None:
        event.stop()
        self._after(self._step(event.choice.key, event.step))

    def _step(self, key: str, step: int) -> TaskIssue | None:
        assert self.facts is not None
        return step_update_choice(self._state, self.facts.opened, key, step, self._settings)

    # The pages

    def _count_again(self) -> None:
        facts = self.facts
        if facts is None or facts.task != self.id:
            return
        if (key := update_count_key(self._state)) != self._counting:
            self._counting, self._count = key, None
            self.count_pages(self._state.model_copy(), self._usable, facts.opened)

    @work(group="count", exclusive=True, description="Count the pages of the update")
    async def count_pages(
        self, state: AddFilesTaskState, snapshot: OpenBackupSnapshot | None, opened: OpenBackup
    ) -> None:
        control = ExecutionControl()
        # How much there is comes first: it takes much less time than the pages.
        measured = await control.run_in_thread(partial(self._measure, state))
        self._take_count(measured)
        if snapshot is None or measured.problem is not None or not state.answered:
            return
        count = replace(measured, problem=update_problem("ADD_FILES_PAGES_NOT_COUNTED"))
        with Attempt():
            async with opened.turn:
                count = await control.run_in_thread(
                    partial(self._count_pages, state, snapshot, measured)
                )
        self._take_count(count)

    def _take_count(self, count: UpdateCount) -> None:
        if count.is_of(self._state):
            self._count = count
            self._show_count()

    @property
    def _plan(self) -> PagePlan:
        known = self._known
        plan = known.plan if known is not None else None
        return plan or update_documents(self._state)

    def _show_documents(self) -> None:
        if (snapshot := self._usable) is not None:
            readiness = self._readiness
            counting = readiness is not None and readiness.kind == "counting"
            self.documents = update_rows(self._plan, snapshot, counting=counting)
            self.show_page()

    def show_page(self) -> None:
        if (snapshot := self._usable) is None:
            return
        documents = {document.kind: document for document in reversed(self._plan.documents)}
        document = documents.get(self.lit_document, documents["backup"])
        self.draw_page(_drawing(self._state, snapshot, self._settings), document)

    def step_print(self, *, design: int = 0, paper: int = 0) -> None:
        step_print_choice(self._state, self._settings, design=design, paper=paper)

    # The folder

    @property
    def _folder(self) -> Path | None:
        facts, snapshot = self.facts, self._usable
        if facts is None or snapshot is None:
            return None
        return update_folder(self._state, snapshot, facts.folder)

    @property
    def _loadable(self) -> tuple[Path, ...]:
        """The pages in the folder of the update, if they can join the opened backup."""

        check = self._folder_check
        source = self.facts.opened.source if self.facts is not None else None
        return (
            check.pages if check is not None and source is not None and source.takes_files else ()
        )

    def _look_at_the_folder_again(self) -> None:
        folder = self._folder
        if folder is not None and folder != self._looking_at:
            self._looking_at, self._folder_check = folder, None
            self.look_at_folder(folder)

    @work(group="folder", exclusive=True, description="Look at the folder of the update")
    async def look_at_folder(self, folder: Path) -> None:
        check = await ExecutionControl().run_in_thread(partial(self._check_folder, folder))
        if folder == self._looking_at:
            self._folder_check = check
            self._show_bar()

    def change_folder(self) -> None:
        if (folder := self._folder) is not None:
            question = "Save the update in"
            self.ask(Picker(question, takes="folders", chosen=folder.parent), self._save_in)

    def _save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths and (folder := self._folder) is not None:
            self._state.output_dir = paths[0] / folder.name
            self.show_task()

    # The options

    def _option_rows(self) -> tuple[ChoiceRow, ...]:
        assert self.facts is not None
        return update_options(self._state, self.facts.opened, self._settings)

    def more_options(self) -> None:
        self._options = OptionsDialog(
            "More options",
            "most updates need none of these",
            rows=self._option_rows,
            step=self._step_option,
            ask=self._ask_option,
            store=self._store_option,
        )
        self.ask(self._options, self._forget_options)

    def _forget_options(self, _answer: None) -> None:
        self._options = None

    def _step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = self._step(key, step)
        self.show_task()
        return issue

    def _ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        assert self.facts is not None
        source, folder = self.facts.opened.source, self.facts.folder
        if key == "base_dir":
            files = self._state.new_files
            return Picker(
                "Keep paths from",
                takes="folders",
                start=files[0].parent if files else folder,
                chosen=self._state.base_dir,
                nothing="Automatic",
            )
        if key == "signatures":
            apart = (source.signature_text or source.signature_codes) if source else None
            question = "Read the signatures from"
            return Picker(question, takes="files", start=folder, chosen=apart, nothing="The backup")
        return Picker(
            "Read the backup from",
            several=True,
            start=folder,
            nothing="Type its text",
            read_folder=_list_backups,
            describe=describe_backup_files,
        )

    def _store_option(self, key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        assert self.facts is not None
        opened = self.facts.opened
        if key == "base_dir":
            self._state.base_dir = paths[0] if paths else None
            self.show_task()
        elif key == "signatures":
            self.take_signatures(opened, paths)
        else:
            self.take_source(opened, paths)
        return None

    # The run

    def go_on(self) -> None:
        facts, snapshot, folder, known = self.facts, self._usable, self._folder, self._known
        if facts is None or not self.bar.letter or self._passed_on:
            return
        if not self._state.new_files:
            self.action_add()
        elif self._way_out_is("leave_out"):
            self._leave_out_problems()
        elif self._way_out_is("change_folder") and self._loadable:
            self._join_pages(facts.opened, self._loadable)
        elif self._way_out_is("change_folder"):
            self.change_folder()
        elif snapshot is not None and folder is not None and known is not None:
            self.approve(self._state.model_copy(), snapshot, folder, known, facts)

    def _join_pages(self, opened: OpenBackup, pages: Sequence[Path]) -> None:
        opened.add_pages(pages)
        self.post_message(self.BackupChanged())

    @work(group="approve", exclusive=True, description="Look once more before the last look")
    async def approve(
        self,
        state: AddFilesTaskState,
        snapshot: OpenBackupSnapshot,
        folder: Path,
        count: UpdateCount,
        facts: DeskFacts,
    ) -> None:
        """Open the last look at what was on screen when the user asked for it."""

        self._folder_check = await ExecutionControl().run_in_thread(
            partial(self._check_folder, folder)
        )
        self._show_bar()
        if self.bar.way_out:
            return
        run = await self.look_once_more(facts, partial(update_to_run, state, snapshot, folder))
        if run is None:
            return
        if self.facts is facts and count.is_of(self._state) and not self._passed_on:
            self._passed_on = True
            job = add_files_job(run, snapshot, folder, count, facts, self._settings)
            self.post_message(TaskScreen.RunAsked(job))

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

        facts, result = self.facts, ending.result
        if facts is None or result is None or facts.opened.source is None:
            return
        if not facts.opened.source.takes_files:
            self.tell(_AS_TEXT)
            return
        facts.opened.add_pages(result.recovery_check_paths)
        # The next question answers itself: this update was made just now.
        facts.opened.expect_newest("".join(ending.story.fingerprint))
        task = facts.read_states()["replace_recovery_docs"]
        require_state(task, ReplaceRecoveryDocsTaskState).set_recovery_quorum(
            sheets.required, sheets.total
        )
        self.post_message(self.TaskAsked("replace_recovery_docs"))


def add_files_job(
    run: AddFilesTaskState,
    snapshot: OpenBackupSnapshot,
    folder: Path,
    count: UpdateCount,
    facts: DeskFacts,
    settings: SettingsTaskState,
) -> RunJob:
    """What the run screen needs to look at this update once more and to make it."""

    return RunJob(
        task="add_files",
        folder=facts.folder,
        state=run,
        stories=AddFilesStories.of(run, snapshot, count, facts.answer),
        secrets=(run.passphrase,),
        plan=count.plan or update_documents(run),
        draw=_drawing(run, snapshot, settings),
        told=frozenset({"ADD_FILES_STALE_SOURCE_ACCEPTED"}),
        names={"backup": update_name(snapshot)},
        places=(folder,),
        new_sheets=run.create_recovery_sheets,
        here=facts.here,
    )


def _drawing(
    state: AddFilesTaskState, snapshot: OpenBackupSnapshot, settings: SettingsTaskState
) -> Callable[[DocumentPages], Document]:
    """What draws a PDF of this update, with the design and the paper of now."""

    design, paper_size = print_choices(state, settings)
    number = snapshot.newest.index + 1 if snapshot.newest is not None else None
    return partial(_drawn, design, paper_size, state.new_sheets, number, snapshot.backup_id)


def _drawn(
    design: str,
    paper_size: str,
    sheets: SheetQuorum | None,
    update_number: int | None,
    backup_id: str | None,
    document: DocumentPages,
) -> Document:
    name, place = _SHORT_NAMES[document.kind], None
    if sheets is not None and document.kind == "sheet":
        number = document.number or 1
        name = f"{name} {number}"
        place = ShardPosition(index=number, total=sheets.total, threshold=sheets.required)
    printed = PrintedDocument(
        document.kind,
        made_by="add_files",
        sheet=place,
        update_number=update_number,
        backup_id=backup_id,
        codes=document.codes,
    )
    page = page_sketch(design, paper_size, printed, 1, document.pages)
    return Document(kind=document.kind, name=name, page=page, pages=document.pages)


def _list_backups(folder: Path) -> FolderListing:
    return mark_backup_files(list_folder(folder))


__all__ = ["AddPanel", "FileItem", "NewFiles", "add_files_job"]
