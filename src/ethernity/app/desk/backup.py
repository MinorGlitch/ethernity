"""New backup: which files, what opens them again, how they are printed and where they are saved."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import (
    Button,
    ContentSwitcher,
    Footer,
    Input,
    Label,
    ListView,
    ProgressBar,
    Tree,
)

from ethernity.app.desk.controls import (
    DocumentItem,
    DocumentList,
    FileTree,
    ValueList,
    ValueRow,
)
from ethernity.app.desk.dialogs import (
    NO_CODES,
    DeskDialog,
    Masthead,
    OptionsDialog,
    PassphraseDialog,
    TaskScreen,
)
from ethernity.app.desk.parts import (
    BackupDocuments,
    BackupFiles,
    FindInput,
    GoOnButton,
    NamedValue,
    SavePlace,
    SheetCards,
    Words,
    prints_slab,
    slab_head,
)
from ethernity.app.desk.picker import FolderLine, Picker
from ethernity.app.desk.pictures import Document, PageView
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.output_paths import open_documents
from ethernity.app.path_selection import picker_root
from ethernity.core.app_paths import user_cache_dir_path
from ethernity.core.execution_control import ExecutionControl
from ethernity.page_sizes import paper_size_display_name, paper_size_names, resolve_paper_size
from ethernity.render.types import ShardPosition
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_facts import BackupFacts, SheetQuorum
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.design_preview import create_design_preview
from ethernity.tasks.endings import StoryAct, place_name
from ethernity.tasks.endings.backup import BackupStories
from ethernity.tasks.file_scan import (
    PROBLEM_WORDS,
    FileRow,
    InputMeasure,
    biggest_files,
    can_be_marked,
    format_size,
    is_large_backup,
    list_folder,
    measure_input,
    measure_inputs,
    measured_row,
    with_shares,
)
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.output_checks import check_save_folder
from ethernity.tasks.page_layout import with_print_layout
from ethernity.tasks.page_plan import (
    BackupCount,
    DocumentPages,
    DocumentRow,
    PagePlan,
    backup_count_key,
    count_backup,
    document_rows,
    documents_to_make,
)
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.readiness import (
    Readiness,
    WayOut,
    backup_readiness,
    is_counting,
    review_waits_for_count,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_story import task_story
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_ListedFolders = Mapping[str, tuple[FileRow, ...]]

_SIGNS = {"ready": "✓", "counting": "✓", "asks": "·", "wrong": "×"}
_REVIEW, _COUNTING = ("Review pages", "r"), ("Counting pages", "")
_LEAVE_OUT, _NEXT_FILE = ("Leave it out", "space"), ("Next marked file", "")
_WAY_OUT_KEYS = {"show_biggest": "b", "leave_out": "x", "change_folder": "w"}

# What stands on a page that is too narrow for its title.
_SHORT_NAMES: dict[DocumentKind, str] = {
    "backup": "MAIN",
    "guide": "RECOVERY",
    "inventory": "INVENTORY",
    "sheet": "SHARD",
    "signing_sheet": "KEY SHARD",
    "kit": "KIT",
}


class KeyValues(ValueList):
    BINDINGS = [
        Binding("p", "screen.own_passphrase(True)", "use my own passphrase"),
        Binding("p", "screen.own_passphrase(False)", "make one for me"),
    ]


class Backup(TaskScreen):
    """New backup.

    It asks ``read_states`` for the task whenever it needs it, and keeps nothing of it: the app can
    put another one there when the settings change. Everything on screen is worked out again by
    ``show_task`` after each change, and when the screen comes back to the top.

    What takes time runs beside the UI, with a copy of the task: ``count`` counts the pages,
    ``check_folder`` looks at the save folder and ``open_pdfs`` starts the viewer.
    """

    AUTO_FOCUS = "BackupFiles"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (120, "-usual"), (150, "-wide")]
    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "close_find", "close find", key_display="esc"),
        Binding("escape", "dismiss", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
        Binding("r", "review", "review pages", show=False),
        Binding("w", "change_folder", "change folder", show=False),
        Binding("x", "leave_out", "leave out", show=False),
        Binding("b", "biggest(True)", "biggest", show=False),
        Binding("b", "biggest(False)", "back to folders", show=False),
    ]

    # Files. ``listed`` has the folders that were read, as they were then, by their path.
    folder: reactive[Path] = reactive(Path, init=False)
    listed: reactive[_ListedFolders] = reactive[_ListedFolders](dict, init=False)
    measures: reactive[Mapping[str, InputMeasure]] = reactive[Mapping[str, InputMeasure]](
        dict, init=False
    )
    view: reactive[Literal["folders", "biggest", "find"]] = reactive(
        "folders", init=False, bindings=True
    )
    gathered: reactive[tuple[FileRow, ...]] = reactive((), init=False)
    sought: reactive[str] = reactive("", init=False)
    rows: reactive[tuple[FileRow, ...]] = reactive(())
    inside: reactive[_ListedFolders] = reactive[_ListedFolders](dict)
    flat: reactive[bool] = reactive(False)
    large: reactive[bool] = reactive(False, bindings=True)
    above_files: reactive[str | None] = reactive(None)
    below_files: reactive[str] = reactive("")
    file_words: reactive[str] = reactive("")
    size_words: reactive[str] = reactive("")
    found_words: reactive[str] = reactive("")
    fit_words: reactive[str] = reactive("")
    fit_total: reactive[float | None] = reactive(None)
    fit_progress: reactive[float] = reactive(0.0)

    # Key
    choices: reactive[tuple[ChoiceRow | str, ...]] = reactive(())
    own_passphrase: reactive[bool] = reactive(False, bindings=True)
    lit_choice: reactive[str] = reactive("", init=False)
    choice_hint: reactive[str] = reactive("")
    quorum: reactive[SheetQuorum | None] = reactive(None)
    opens_words: reactive[str] = reactive("")
    key_warning: reactive[str] = reactive("")

    # Prints
    design_words: reactive[str] = reactive("")
    paper_words: reactive[str] = reactive("")
    documents: reactive[tuple[DocumentRow, ...]] = reactive(())
    lit_document: reactive[DocumentKind] = reactive[DocumentKind]("backup", init=False)
    page: reactive[Document | None] = reactive(None)

    # The bar. ``count`` and ``readiness`` are None while nothing is known.
    count: reactive[BackupCount | None] = reactive(None, init=False)
    readiness: reactive[Readiness | None] = reactive(None, init=False, bindings=True)
    ready_sign: reactive[str] = reactive("")
    ready_words: reactive[str] = reactive("")
    folder_name: reactive[str] = reactive("")
    save_place: reactive[Path | None] = reactive(None)
    save_refusal: reactive[str] = reactive("", toggle_class="-refused")
    changed_option: reactive[str] = reactive("")
    changed_value: reactive[str] = reactive("")
    button_words: reactive[str] = reactive("")
    button_key: reactive[str] = reactive("")

    def __init__(
        self,
        read_states: Callable[[], Mapping[TaskKey, TaskState]],
        *,
        count: Callable[[BackupTaskState], BackupCount] = count_backup,
        check_folder: Callable[[Path], TaskIssue | None] = check_save_folder,
        open_pdfs: Callable[[tuple[Path, ...]], None] = open_documents,
    ) -> None:
        super().__init__(read_states)
        self._count = count
        self._check_folder = check_folder
        self._open_pdfs = open_pdfs
        self._tree = BackupFiles()
        self._find = FindInput(placeholder="Part of a name", restrict=NO_CODES)
        self._counted = ""
        self._last_count: BackupCount | None = None
        self._marks_on_the_way = 0
        self._readiness_is_new = False
        self._review: Literal["no", "asked", "passed on"] = "no"

    @property
    def task_state(self) -> BackupTaskState:
        """The backup as the app has it now."""
        return require_state(self.read_states()["backup"], BackupTaskState)

    @property
    def saved_settings(self) -> SettingsTaskState:
        return require_state(self.read_states()["settings"], SettingsTaskState)

    # What is where

    def compose(self) -> ComposeResult:
        yield Masthead("New backup")
        yield FolderLine(classes="where").data_bind(Backup.folder)
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                yield from self.files_panel()
                yield from self.key_panel()
            yield from self.prints_panel()
        yield from self.bar_panel()
        yield Footer(show_command_palette=False)

    def files_panel(self) -> ComposeResult:
        with Vertical(classes="slab files"):
            yield slab_head(
                "Files",
                Words().data_bind(words=Backup.file_words),
                Words(classes="size").data_bind(words=Backup.size_words),
            )
            with ContentSwitcher(initial=None).data_bind(current=Backup.above_files):
                with Horizontal(id="fit"):
                    yield ProgressBar(show_percentage=False, show_eta=False).data_bind(
                        total=Backup.fit_total, progress=Backup.fit_progress
                    )
                    yield Words().data_bind(words=Backup.fit_words)
                with Horizontal(id="find"):
                    yield Label("/", classes="slash")
                    yield self._find
                    yield Words().data_bind(words=Backup.found_words)
            yield self._tree.data_bind(Backup.rows, Backup.inside, Backup.flat)
            yield Words(classes="below").data_bind(words=Backup.below_files)

    def key_panel(self) -> ComposeResult:
        with Vertical(classes="slab key"):
            yield slab_head("Key")
            with Horizontal():
                with Vertical(classes="opens"):
                    yield SheetCards().data_bind(Backup.quorum)
                    with Vertical(classes="opens-words"):
                        yield Words().data_bind(words=Backup.opens_words)
                        yield Words(classes="warning").data_bind(words=Backup.key_warning)
                with Vertical(classes="values"):
                    yield KeyValues().data_bind(rows=Backup.choices)
                    yield Words(classes="hint").data_bind(words=Backup.choice_hint)

    def prints_panel(self) -> ComposeResult:
        view = PageView().data_bind(document=Backup.page)
        # The counts come from what is expected, not from finished PDFs.
        view.planned = True
        yield prints_slab(
            view,
            BackupDocuments().data_bind(Backup.documents),
            design=Words().data_bind(words=Backup.design_words),
            paper=Words().data_bind(words=Backup.paper_words),
        )

    def bar_panel(self) -> ComposeResult:
        with Horizontal(classes="bar"):
            yield Words(classes="sign").data_bind(words=Backup.ready_sign)
            yield Words(classes="ready").data_bind(words=Backup.ready_words)
            yield Label("→", classes="to")
            yield Words(classes="folder-name").data_bind(words=Backup.folder_name)
            yield SavePlace().data_bind(
                place=Backup.save_place, shown_folder=Backup.folder, refusal=Backup.save_refusal
            )
            yield NamedValue(classes="changed").data_bind(
                words=Backup.changed_option, value=Backup.changed_value
            )
            yield GoOnButton().data_bind(words=Backup.button_words, shortcut=Backup.button_key)

    def on_mount(self) -> None:
        self.show_first_folder()

    # Textual also calls the method of this name in DeskScreen.
    def on_screen_resume(self) -> None:
        if self._review == "passed on":
            # The files can have changed since the user went on from here.
            self._counted = ""
            self._review = "no"
        self.show_task()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer only the keys that do something now."""

        fits = {
            "find": self.view != "find" and (self.flat or self.large),
            "biggest": self.view != "folders"
            if parameters == (False,)
            else self.view == "folders" and self.large,
            "add": not self.flat,
            "close_find": self.view == "find",
            "dismiss": self.view != "find",
            "leave_out": self._way_out_is("leave_out"),
            "own_passphrase": parameters != (self.own_passphrase,),
        }
        return fits.get(action, True) and super().check_action(action, parameters)

    # The task

    def show_task(self) -> None:
        """Show the task as it is now, and start what has to be found out about it."""

        state, settings = self.task_state, self.saved_settings
        facts = state.facts()
        sheets, needed, *others = state.choice_rows("key", settings)
        self.choices = (sheets, needed, "", *others)
        self._show_hint()
        self.quorum = facts.recovery
        self.opens_words = task_story("backup", facts.recovery).lines[1]
        self.key_warning = "" if facts.recovery else _warning_words(state)
        self.set_class(facts.recovery is None, "-no-sheets")
        self.own_passphrase = state.passphrase is not None

        self.design_words = state.design.title()
        self.paper_words = paper_size_display_name(state.paper_size)
        destination = state.destination()
        self.save_place = destination.parent
        self.folder_name = f"{place_name(destination.folder_name)}/"
        options = state.choice_rows("options", settings)
        self.changed_option, self.changed_value = _changed_words(options)

        if (key := backup_count_key(state)) != self._counted:
            self._counted = key
            self.count = None
            self.count_pages(state.model_copy(deep=True), key)
        self._show_counts()
        self._show_files()
        self._measure_folders()
        self._look_again()

    def _after(self, issue: TaskIssue | None) -> None:
        """Show what a choice has changed, and why it was refused."""

        if self._review == "passed on":
            self._review = "no"
        if issue is not None:
            self._tell(issue.message)
        self.show_task()

    def _tell(self, words: str) -> None:
        self.notify(shown_text(words), severity="warning", markup=False)

    # Counting

    @work(group="count", exclusive=True, description="Count the pages of the backup")
    async def count_pages(self, state: BackupTaskState, key: str) -> None:
        control = ExecutionControl()
        if state.marked:
            # How much there is comes first: it takes much less time than the pages.
            measure = await control.run_in_thread(partial(measure_inputs, state.marked))
            self._take_count(BackupCount(key=key, measure=measure))
        self._take_count(await control.run_in_thread(partial(self._count, state)))

    def _take_count(self, count: BackupCount) -> None:
        if count.key == backup_count_key(self.task_state):
            self.count = count

    def watch_count(self) -> None:
        if not self._is_counting:
            self._last_count = self.count
        self._show_counts()
        self._show_files()
        self._look_again()

    @property
    def _is_counting(self) -> bool:
        return is_counting(self.task_state, self.count)

    @property
    def _waits_for_count(self) -> bool:
        return review_waits_for_count(self.task_state, self.count, self._last_count)

    @property
    def _plan(self) -> PagePlan:
        """The PDFs, with their pages once they are known."""

        plan = self.count.plan if self.count is not None else None
        return plan or documents_to_make(self.task_state)

    def _show_counts(self) -> None:
        count, state = self.count, self.task_state
        measure = count.measure if count is not None else None
        known = measure is not None and measure.complete and bool(state.marked)
        self.file_words = f"{format_count(measure.files, 'file')}, " if measure and known else ""
        self.size_words = format_size(measure.bytes) if measure and known else ""
        self._show_fit(count)
        self.documents = document_rows(self._plan, counting=self._is_counting)
        self._show_page()

    def _show_fit(self, count: BackupCount | None) -> None:
        """Say how much of a backup is used, when that starts to matter."""

        packed = count.packed_bytes if count is not None else None
        over = count is not None and count.over_by is not None
        large = count is not None and is_large_backup(
            count.measure, packed_bytes=packed, limit_bytes=count.limit_bytes
        )
        if count is not None and packed is not None:
            self.fit_total = max(packed, count.limit_bytes)
            self.fit_progress = min(packed, count.limit_bytes)
            self.fit_words = (
                f"{format_size(count.over_by)} too much"
                if count.over_by is not None
                else f"of {format_size(count.limit_bytes)} that fits"
            )
        self.set_class(over, "-over")
        self.large = large or self._way_out_is("show_biggest")
        self._show_above(can_tell=packed is not None)

    def _show_above(self, *, can_tell: bool) -> None:
        if self.view == "find":
            self.above_files = "find"
        else:
            self.above_files = "fit" if can_tell and self.large else None

    # Whether it can be made

    def _look_again(self) -> None:
        """Find out whether the backup can be made as it is now. A review waits for the answer."""

        self._readiness_is_new = False
        self.check_readiness(self.task_state.model_copy(deep=True), self.count)

    @work(group="readiness", exclusive=True, description="Check whether the backup can be made")
    async def check_readiness(self, state: BackupTaskState, count: BackupCount | None) -> None:
        self.readiness = await asyncio.to_thread(_readiness, state, count, self._check_folder)
        self._readiness_is_new = True
        self._go_on_if_asked()

    def watch_readiness(self, readiness: Readiness | None) -> None:
        if readiness is None:
            return
        wrong = readiness.kind == "wrong"
        self.set_class(wrong, "-wrong")
        self.set_class(readiness.kind == "asks", "-asks")
        self.ready_sign = _SIGNS[readiness.kind]
        self.ready_words = readiness.words
        # What is wrong with the files is told where the files are.
        told_there = self._way_out_is("leave_out") or self._way_out_is("show_biggest")
        self.save_refusal = (readiness.detail or "") if wrong and not told_there else ""
        self._show_fit(self.count)
        self._show_button()

    def _way_out_is(self, key: str) -> bool:
        way_out = self.readiness.way_out if self.readiness is not None else None
        return way_out is not None and way_out.key == key

    def _show_button(self) -> None:
        way_out: WayOut | None = self.readiness.way_out if self.readiness is not None else None
        if way_out is None:
            words, key = _COUNTING if self._waits_for_count else _REVIEW
            # While the user types a name, the key is only a letter.
            self.button_words, self.button_key = words, "" if self.view == "find" else key
        elif way_out.key == "show_biggest" and self.view == "biggest":
            row = self._tree.lit_row
            is_out = row is not None and row.marked == "no"
            # On a file that is out, space would mark it again.
            self.button_words, self.button_key = _NEXT_FILE if is_out else _LEAVE_OUT
        else:
            self.button_words, self.button_key = way_out.label, _WAY_OUT_KEYS[way_out.key]
        self.set_class(way_out is not None, "-way-out")

    @on(Button.Pressed)
    def go_on(self) -> None:
        if self._way_out_is("change_folder"):
            self.action_change_folder()
        elif self._way_out_is("leave_out"):
            self.action_leave_out()
        elif self._way_out_is("show_biggest") and self.view == "biggest":
            self._leave_out_lit_file()
        elif self._way_out_is("show_biggest"):
            self.action_biggest(True)
        else:
            self.action_review()

    def _leave_out_lit_file(self) -> None:
        """Leave out the file under the cursor. From one that is out, go to the next that is not."""

        lit = self._tree.lit_row
        if lit is None:
            return
        if lit.marked != "no":
            # The cursor can be out of view. Nobody should leave out a file without seeing it.
            self._tree.scroll_to_line(self._tree.cursor_line, animate=False)
            self._change_marks((Path(lit.key),), marked=False)
            return
        place = self.rows.index(lit)
        after = (*self.rows[place:], *self.rows[:place])
        if (following := next((row for row in after if row.marked != "no"), None)) is not None:
            self._tree.light(following.key)

    def action_review(self) -> None:
        # A mark made in the same instant comes from the list. This goes the same way, behind it.
        self._tree.post_message(self._tree.AllAsked())

    @on(BackupFiles.AllAsked)
    def ask_for_review(self) -> None:
        if self._review == "no":
            self._review = "asked"
            self._go_on_if_asked()

    def _go_on_if_asked(self) -> None:
        """Answer the wish for a review, once everything about the backup is known."""

        readiness = self.readiness
        waits = self._marks_on_the_way or not self._readiness_is_new or self._waits_for_count
        if self._review != "asked" or waits or readiness is None:
            return
        if not readiness.blocks:
            self._review = "passed on"
            count = self.count or BackupCount(key=backup_count_key(self.task_state))
            self.post_message(self.RunAsked(backup_job(self.task_state, count, self.folder)))
            return
        self._review = "no"
        self._tell(readiness.detail or readiness.words)
        if not self.task_state.marked:
            self._tree.focus()

    # Folders

    @work(group="folders", exclusive=True, description="Read the folder to begin in")
    async def show_first_folder(self) -> None:
        folder = await asyncio.to_thread(_first_folder, self.task_state.marked)
        await self._list((folder,))
        self.folder = folder
        self._show_files()

    @work(group="folders", exclusive=True, description="Show a file in its folder")
    async def show_in_folder(self, path: Path) -> None:
        top = self.folder if path.is_relative_to(self.folder) else path.parent
        around = [folder for folder in reversed(path.parents) if folder.is_relative_to(top)]
        await self._list(around)
        self.folder = top
        self.view = "folders"
        self._show_files()
        self._tree.light_inside(map(str, around[1:]), str(path))
        self._tree.focus()

    @on(Tree.NodeExpanded)
    def open_folder(self, event: Tree.NodeExpanded[FileRow]) -> None:
        if event.node.data is not None:
            self.read_inside(Path(event.node.data.key))

    @work(group="inside", description="Read a folder in the list")
    async def read_inside(self, folder: Path) -> None:
        await self._list((folder,))

    async def _list(self, folders: Sequence[Path]) -> None:
        """Read folders, without those that were read before."""

        for folder in folders:
            if str(folder) not in self.listed:
                listing = await asyncio.to_thread(list_folder, folder, self.task_state.marked)
                listed = {**self.listed, str(folder): listing.rows}
                if listing.problem is not None:
                    listed = _with_problem(listed, str(folder), listing.problem)
                self.listed = listed

    def _measure_folders(self) -> None:
        """Measure the folders that are marked or were opened, and no others.

        The list can be of a home folder, and going through all of that takes very long.
        """

        lookup = self.task_state.mark_lookup()
        folders = [
            row.key
            for rows in self.listed.values()
            for row in rows
            if row.folder
            and row.key not in self.measures
            and (row.key in self.listed or lookup.state(Path(row.key)) == "yes")
        ]
        if folders:
            self.measure_folders(folders)

    @work(group="measure", exclusive=True, description="Measure the marked and the open folders")
    async def measure_folders(self, folders: Sequence[str]) -> None:
        for folder in folders:
            measure = await ExecutionControl().run_in_thread(partial(measure_input, Path(folder)))
            self.measures = {**self.measures, folder: measure}

    # The list of files

    def watch_folder(self) -> None:
        self._show_files()

    def watch_listed(self) -> None:
        self._show_files()
        self._measure_folders()

    def watch_measures(self) -> None:
        self._show_files()

    def watch_gathered(self) -> None:
        self._show_files()

    def watch_sought(self) -> None:
        self._show_files()

    def watch_view(self) -> None:
        self.flat = self.view != "folders"
        self._show_fit(self.count)
        self._show_button()
        self._show_files()

    def _show_files(self) -> None:
        top = str(self.folder)
        if self.view == "folders":
            shown = self.listed
        else:
            shown = {top: tuple(row for row in self.gathered if self._is_sought(row))}
        self.found_words = f"{len(shown.get(top, ()))} found"
        marked = _with_marks(shown, self.task_state, self.count, self.measures)
        self.inside = {folder: rows for folder, rows in marked.items() if folder != top}
        self.rows = marked.get(top, ())
        self._show_button()
        nothing = self.view == "folders" and top in self.listed and not self.rows
        self.below_files = "Nothing can be seen in this folder." if nothing else ""

    def _is_sought(self, row: FileRow) -> bool:
        return self.view != "find" or self.sought.casefold() in Path(row.key).name.casefold()

    @on(Tree.NodeHighlighted)
    def look_at_file(self) -> None:
        self._show_button()

    @on(BackupFiles.Located)
    def locate(self, event: BackupFiles.Located) -> None:
        self.show_in_folder(Path(event.row.key))

    def action_find(self) -> None:
        self._find.clear()
        self.sought = ""
        self.view = "find"
        self._find.focus()
        self.gather()

    @on(Input.Changed)
    def look_for(self, event: Input.Changed) -> None:
        event.stop()
        self.sought = event.value

    def action_close_find(self) -> None:
        self.view = "folders"
        self._tree.focus()

    def action_biggest(self, show: bool) -> None:
        self.view = "biggest" if show else "folders"
        self._tree.focus()
        if show:
            self.gather()

    @work(group="gather", exclusive=True, description="List the files in the marked folders")
    async def gather(self) -> None:
        """List the marked files, the largest first. To find one, also those in open folders."""

        self.gathered = ()
        folders, listed = self.folder, self.listed if self.view == "find" else {}
        self.gathered = await ExecutionControl().run_in_thread(
            partial(_files_in_one_list, self.task_state.marked, listed, folders)
        )

    # Marks

    @on(FileTree.Marked)
    def change_mark(self, event: FileTree.Marked) -> None:
        row = event.row
        if can_be_marked(row):
            self._change_marks((Path(row.key),))
        else:
            self._tell(f"{Path(row.key).name} can't be backed up: {row.problem}")

    def action_leave_out(self) -> None:
        if self.count is not None:
            self._change_marks(self.count.problem_paths, marked=False)

    def action_add(self) -> None:
        question = "Add to the backup"
        self._ask(Picker(question, several=True, start=self.folder), self._add)

    def _add(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._change_marks(paths, marked=True)
            self.show_in_folder(paths[0])

    def _change_marks(self, paths: tuple[Path, ...], *, marked: bool | None = None) -> None:
        """Mark files or leave them out. Without ``marked``, do what they are not."""

        self._marks_on_the_way += 1
        self.store_marks(paths, marked)

    @work(group="marks", description="Mark files or leave them out")
    async def store_marks(self, paths: tuple[Path, ...], marked: bool | None) -> None:
        # Marking looks at the disk, so it works on a copy. The marks can change meanwhile.
        while True:
            before = self.task_state.marked
            changed = self.task_state.model_copy(deep=True)
            issue = await asyncio.to_thread(_mark_all, changed, paths, marked)
            if self.task_state.marked == before:
                break
        self.task_state.input_paths = changed.input_paths
        self.task_state.input_dirs = changed.input_dirs
        self._marks_on_the_way -= 1
        self._after(issue)

    # Key

    @on(ListView.Highlighted, "KeyValues")
    def explain_choice(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, ValueRow):
            self.lit_choice = event.item.choice.key

    def watch_lit_choice(self) -> None:
        self._show_hint()

    def _show_hint(self) -> None:
        rows = (row for row in self.choices if not isinstance(row, str))
        self.choice_hint = next((row.hint or "" for row in rows if row.key == self.lit_choice), "")

    @on(ValueRow.Changed)
    def change_choice(self, event: ValueRow.Changed) -> None:
        self._after(self._step_choice(event.choice.key, event.step))

    def _step_choice(self, key: str, step: int) -> TaskIssue | None:
        return self.task_state.step_choice(key, step, self.saved_settings)

    def action_own_passphrase(self, own: bool) -> None:
        if own:
            question, reason = (
                "Your own passphrase",
                "Ethernity can't show or reset it later. Write it down.",
            )
            self._ask(PassphraseDialog(question, reason), self._take_passphrase)
        else:
            self._after(self.task_state.set_own_passphrase(None))

    def _take_passphrase(self, passphrase: str | None) -> None:
        if passphrase is not None:
            self._after(self.task_state.set_own_passphrase(passphrase))

    # Prints

    @on(ListView.Highlighted, "BackupDocuments")
    def look_at_document(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, DocumentItem):
            self.lit_document = event.item.document.kind

    def watch_lit_document(self) -> None:
        self._show_page()

    def _show_page(self) -> None:
        """Show the first page of the lit document."""

        state = self.task_state
        documents = {document.kind: document for document in reversed(self._plan.documents)}
        document = documents.get(self.lit_document, documents["backup"])
        if self.page is not None and self.page.pages != document.pages:
            # The old number must not stay until the page is drawn.
            self.page = replace(self.page, pages=None)
        printed = _printed(document, state.facts())
        self.draw_page(state.design, state.paper_size, printed, document.pages)

    @work(group="page", exclusive=True, description="Read how a page looks")
    async def draw_page(
        self, design: str, paper_size: str, printed: PrintedDocument, pages: int | None
    ) -> None:
        page = await asyncio.to_thread(page_sketch, design, paper_size, printed, 1, pages)
        self.page = Document(
            kind=printed.kind, page=page, name=_SHORT_NAMES[printed.kind], pages=pages
        )

    @on(DocumentList.DesignStepped)
    def change_design(self, event: DocumentList.DesignStepped) -> None:
        state = self.task_state
        for design in _others(state.design, self.saved_settings.available_designs, event.step):
            if _can_print(state, design, state.paper_size):
                state.design = design
                break
        self._after(None)

    def action_next_paper(self) -> None:
        state = self.task_state
        for paper_size in _others(state.paper_size, paper_size_names(), 1):
            if _can_print(state, state.design, paper_size):
                state.paper_size = paper_size
                break
        self._after(None)

    @work(group="sample", exclusive=True, description="Make a sample PDF and open it")
    async def action_open_sample(self) -> None:
        state = self.task_state
        try:
            sample = await asyncio.to_thread(
                create_design_preview,
                state.design,
                resolve_paper_size(state.paper_size),
                user_cache_dir_path() / "design-previews",
            )
            await asyncio.to_thread(self._open_pdfs, (sample,))
        except (OSError, RuntimeError, ValueError):
            self._tell("The sample can't be opened.")

    # Dialogs and other places

    def _ask(self, dialog: DeskDialog, take: Callable[..., None] | None = None) -> None:
        """Open a dialog. A second key can arrive before the first one has opened its own."""

        if self.is_active:
            self.app.push_screen(dialog, take)

    def action_change_folder(self) -> None:
        folder = self.task_state.destination().parent
        self._ask(Picker("Save the backup in", takes="folders", chosen=folder), self._save_in)

    def _save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self.task_state.output_dir = paths[0]
            self._after(None)

    def action_more_options(self) -> None:
        self._ask(
            OptionsDialog(
                "More options",
                "most backups need none of these",
                rows=lambda: self.task_state.choice_rows("options", self.saved_settings),
                step=self._step_choice,
                ask=self._ask_option,
                store=self._store_option,
            )
        )

    def _ask_option(self, _key: str) -> DeskDialog[tuple[Path, ...]]:
        """The folder to keep paths from is the only option that is picked."""

        return Picker(
            "Keep paths from",
            takes="folders",
            start=self.folder,
            chosen=self.task_state.base_dir,
            nothing="Automatic",
        )

    def _store_option(self, _key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        self.task_state.set_base_dir(paths[0] if paths else None)
        return None

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act == "choose_folder":
            self.action_change_folder()
        elif act == "larger_codes":
            self.action_more_options()
        super().go_on_after(ending, act)


def _first_folder(marked: tuple[Path, ...]) -> Path:
    """The folder that all marks are in, or else the one the app was started in."""

    try:
        around = [Path(os.path.commonpath([path.parent for path in marked]))] if marked else []
        return picker_root(around)
    except (OSError, ValueError):
        return Path.home()


def _with_problem(listed: _ListedFolders, key: str, problem: str) -> dict[str, tuple[FileRow, ...]]:
    """Note on the row of a folder that it could not be read."""

    return {
        folder: tuple(replace(row, problem=problem) if row.key == key else row for row in rows)
        for folder, rows in listed.items()
    }


def _with_marks(
    listed: _ListedFolders,
    state: BackupTaskState,
    count: BackupCount | None,
    measures: Mapping[str, InputMeasure],
) -> dict[str, tuple[FileRow, ...]]:
    """Add to the rows what is marked, how large the folders are and what the count found wrong."""

    lookup = state.mark_lookup()
    problem = count.measure.problem if count is not None and count.measure is not None else None
    refused = frozenset(map(str, count.problem_paths)) if count is not None else frozenset()

    def shown(row: FileRow) -> FileRow:
        if (measure := measures.get(row.key)) is not None:
            row = measured_row(row, measure)
        if problem is not None and row.key in refused:
            row = replace(row, problem=PROBLEM_WORDS[problem])
        return replace(row, marked=lookup.state(Path(row.key)))

    every_row = (shown(row) for rows in listed.values() for row in rows)
    rows = iter(with_shares(every_row, opened=listed))
    return {folder: tuple(next(rows) for _ in old) for folder, old in listed.items()}


def _files_in_one_list(
    marked: tuple[Path, ...], listed: _ListedFolders, folder: Path
) -> tuple[FileRow, ...]:
    """List the marked files and those in ``listed``, and say in which folder each one is."""

    files = {row.key: row for rows in listed.values() for row in rows if not row.folder}
    files.update((row.key, row) for row in biggest_files(marked))
    rows = sorted(files.values(), key=lambda row: (-(row.size or 0), row.key))
    return tuple(replace(row, name=_name_and_folder(Path(row.key), folder)) for row in rows)


def _name_and_folder(path: Path, folder: Path) -> str:
    if path.parent == folder:
        return path.name
    around = path.parent
    where = around.relative_to(folder) if around.is_relative_to(folder) else display_path(around)
    return f"{path.name}  in {where}/"


def _mark_all(
    state: BackupTaskState, paths: tuple[Path, ...], marked: bool | None
) -> TaskIssue | None:
    for path in paths:
        wanted = state.mark_state(path) != "yes" if marked is None else marked
        issue = state.mark(path) if wanted else state.unmark(path)
        if issue is not None:
            return issue
    return None


def _readiness(
    state: BackupTaskState,
    count: BackupCount | None,
    check_folder: Callable[[Path], TaskIssue | None],
) -> Readiness:
    return backup_readiness(state, count, check_folder(state.destination().parent))


def _warning_words(state: BackupTaskState) -> str:
    warnings = state.preview().warnings
    return " ".join(issue.message for issue in warnings if issue.section == "recovery")


def _changed_words(options: Iterable[ChoiceRow]) -> tuple[str, str]:
    """Name the option that is not as usual, with its value, or say how many there are."""

    changed = [row for row in options if row.changed]
    if len(changed) == 1:
        return changed[0].label, changed[0].value
    return f"{len(changed)} changed options" if changed else "", ""


def _printed(document: DocumentPages, facts: BackupFacts) -> PrintedDocument:
    quorum = facts.signing_recovery if document.kind == "signing_sheet" else facts.recovery
    if document.number is None or quorum is None:
        return PrintedDocument(document.kind, codes=document.codes)
    place = ShardPosition(index=document.number, total=quorum.total, threshold=quorum.required)
    return PrintedDocument(document.kind, sheet=place)


def backup_job(state: BackupTaskState, count: BackupCount, folder: Path) -> RunJob:
    """What the run screen needs to look at this backup once more and to make it.

    ``count`` can still be without pages, and ``folder`` is where the user is.
    """

    approved = state.model_copy(deep=True)
    stories = BackupStories.of(approved, count)
    return RunJob(
        task="backup",
        folder=folder,
        state=approved,
        stories=stories,
        secrets=(approved.passphrase,),
        plan=stories.plan,
        draw=partial(_drawn, state.model_copy(deep=True)),
    )


def _drawn(state: BackupTaskState, document: DocumentPages) -> Document:
    """One PDF of the backup, with its number in the name."""

    printed = _printed(document, state.facts())
    name = _SHORT_NAMES[document.kind]
    return Document(
        kind=document.kind,
        page=page_sketch(state.design, state.paper_size, printed, 1, document.pages),
        name=name if document.number is None else f"{name} {document.number}",
        pages=document.pages,
    )


def _others(current: str, names: Sequence[str], step: int) -> Iterable[str]:
    """The names after this one, or before it, and round again until all others were there."""

    place = names.index(current) if current in names else 0
    turned = [*names[place:], *names[:place]]
    return (name for name in turned[::step] if name != current)


def _can_print(state: BackupTaskState, design: str, paper_size: str) -> bool:
    try:
        with_print_layout(state, design=design, paper_size=paper_size)
    except ValueError:
        # Its text has the whole task in it, so nobody gets to see it.
        return False
    return True


__all__ = ["Backup", "backup_job"]
