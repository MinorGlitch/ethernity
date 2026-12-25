"""Rebuild: one new backup of everything in the opened one, and what becomes of its passphrase."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable, Mapping
from functools import partial
from pathlib import Path
from typing import ClassVar, Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Button, Label, Tree

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import FileTree
from ethernity.app.desk.dialogs import DeskDialog, OptionsDialog, TaskScreen
from ethernity.app.desk.parts import PanelDocuments, Words, slab_head
from ethernity.app.desk.picker import Picker
from ethernity.app.desk.pictures import Document
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.desk.task_panel import BarFacts, DeskFacts, PrintingPanel
from ethernity.core.execution_control import ExecutionControl
from ethernity.page_sizes import paper_size_display_name, paper_size_names
from ethernity.render.types import ShardPosition
from ethernity.tasks.backup_facts import RECOMMENDED_RECOVERY
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.endings import StoryAct, place_name
from ethernity.tasks.endings.rebuild import RebuildStories
from ethernity.tasks.file_scan import FileRow, format_size
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.open_backup import OpenBackupSnapshot
from ethernity.tasks.output_checks import planned_backup_output
from ethernity.tasks.page_plan import DocumentPages, DocumentRow, PagePlan
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.rebuild import (
    BACKUP_NOT_READ,
    PAGES_NOT_COUNTED,
    NewSheets,
    RebuildCount,
    RebuildTaskState,
    RebuiltContents,
    check_rebuild_folder,
    count_rebuild,
    documents_to_rebuild,
    read_contents,
    rebuild_choices,
    rebuild_count_key,
    rebuild_readiness,
    rebuild_rows,
    rebuild_to_run,
    rebuilt_names,
    sheets_to_make,
    step_print_choice,
    step_rebuild_choice,
)
from ethernity.tasks.restore import FilesInside, files_inside
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import require_state

# What stands on a page that is too narrow for its title.
_SHORT_NAMES: Mapping[str, str] = dict(
    backup="MAIN", guide="RECOVERY", inventory="INVENTORY", sheet="SHARD", signing_sheet="KEY SHARD"
)
_WITH_SHEETS = NewSheets(RECOMMENDED_RECOVERY)

ReadContents = Callable[[RebuildTaskState], RebuiltContents]
CountPages = Callable[[RebuildTaskState, OpenBackupSnapshot, RebuiltContents], RebuildCount]


class RebuildDocuments(PanelDocuments):
    """The PDFs of the new backup, with ``lit`` as the lit one."""

    lit: reactive[DocumentKind] = reactive[DocumentKind]("backup")

    def watch_lit(self, lit: DocumentKind) -> None:
        places = (place for place, row in enumerate(self.documents) if row.kind == lit)
        self.index = next(places, self.index)


class RebuildPanel(PrintingPanel):
    """What goes into the new backup, and what is printed.

    ``bare`` is True when the old backup has no sheets. Then the passphrase is printed in the new
    guide, and the user has to agree to that first. The answer is kept in the task.
    """

    HAS_OPTIONS: ClassVar[bool] = True
    BINDINGS = [
        Binding("a", "load_old_sheet", "load old sheet"),
        Binding("g", "print_in_guide", "print in guide"),
    ]

    bare: reactive[bool] = reactive(False, toggle_class="-bare", bindings=True)
    agreed: reactive[bool] = reactive(False, toggle_class="-agreed", bindings=True)
    old_sheets: reactive[str] = reactive("")

    contents: reactive[FilesInside] = reactive(FilesInside)
    rows: reactive[tuple[FileRow, ...]] = reactive(())
    inside: reactive[Mapping[str, tuple[FileRow, ...]]] = reactive[
        Mapping[str, tuple[FileRow, ...]]
    ](dict)
    file_words: reactive[str] = reactive("")
    size_words: reactive[str] = reactive("")

    documents: reactive[tuple[DocumentRow, ...]] = reactive(
        lambda: rebuild_rows(documents_to_rebuild(RebuildTaskState()), _WITH_SHEETS, counting=False)
    )

    def __init__(
        self,
        id: str | None = None,
        *,
        check_folder: Callable[[RebuildTaskState, Path], TaskIssue | None] = check_rebuild_folder,
        read: ReadContents = read_contents,
        count: CountPages = count_rebuild,
    ) -> None:
        super().__init__(id=id)
        self._read, self._lay_out = read, count
        self._check_folder = check_folder
        self._options: OptionsDialog | None = None
        # What the workers were asked last, and what they found.
        self._counting: Hashable = None
        self._count: RebuildCount | None = None
        self._looking_at: Hashable = None
        self._folder_issue: TaskIssue | None = None
        self._visit = 0
        self._review: Literal["no", "asked", "passed on"] = "no"

    def compose(self) -> ComposeResult:
        with Vertical(classes="contents"):
            with Vertical(classes="slab key"):
                yield slab_head("Key", Words().data_bind(words=RebuildPanel.old_sheets))
                yield Label("Your passphrase will be printed in the guide.", classes="printed")
                yield Label("That guide then opens the whole backup by itself.", classes="why")
                with Horizontal(classes="answer"):
                    yield Label("a", classes="letter")
                    yield Button("Load an old sheet", classes="load")
                yield Label("then you get new sheets", classes="then")
                with Horizontal(classes="answer print"):
                    yield Label("g", classes="letter")
                    yield Button("Print it in the guide", classes="agree")
                yield Label("You said it may be printed.", classes="agreed")
            with Vertical(classes="slab files"):
                yield slab_head(
                    "Files inside",
                    Words(classes="count").data_bind(words=RebuildPanel.file_words),
                    Words().data_bind(words=RebuildPanel.size_words),
                )
                yield FileTree(mode="viewing").data_bind(RebuildPanel.rows, RebuildPanel.inside)
        documents = RebuildDocuments().data_bind(lit=RebuildPanel.lit_document)
        # The guide can still grow by a page when it is made.
        yield self.prints(documents, planned=True)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Offer the answers about the passphrase only while there is a question."""

        fits = {"load_old_sheet": self.bare, "print_in_guide": self.bare and not self.agreed}
        return fits.get(action, True) and super().check_action(action, parameters)

    @property
    def _state(self) -> RebuildTaskState:
        """The task, also while another one is in front."""

        assert self.facts is not None
        return require_state(self.facts.read_states()["rebuild"], RebuildTaskState)

    @property
    def _settings(self) -> SettingsTaskState:
        assert self.facts is not None
        return require_state(self.facts.read_states()["settings"], SettingsTaskState)

    # What is on screen

    def show_task(self) -> None:
        """Show the task as it is now, and start what has to be found out about it."""

        facts, state = self.facts, self._state
        if facts is None:
            return
        if facts.visit != self._visit:
            self._visit = facts.visit
            if self._review == "passed on":
                self._review = "no"
        snapshot = facts.snapshot
        self.design_words = state.design.title()
        self.paper_words = paper_size_display_name(state.paper_size)
        if snapshot is not None and snapshot.newest is not None:
            newest = snapshot.newest
            self.contents = files_inside(newest)
            self.file_words = f"{format_count(len(newest.files), 'file')}, "
            self.size_words = format_size(newest.size)
            waiting = snapshot.sheet_count("passphrase")
            self.old_sheets = waiting.words if waiting is not None else "no old sheets"
            self.agreed = state.may_print_passphrase(snapshot)
        self.bare = self._usable is not None and self._sheets.passphrase_is_printed
        if self._options is not None:
            # A file that was chosen in there is looked at after the choice.
            self._options.rows = self._choices()
        self._count_again()
        self._look_at_the_folder_again()
        self._show_documents()
        self._show_bar()
        if self._review == "asked":
            # The look that has begun is at what was here before.
            self._ask_for_review()

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        """The opened backup, if it can be rebuilt."""

        snapshot = self.facts.snapshot if self.facts is not None else None
        return snapshot if snapshot is not None and snapshot.refusal("rebuild") is None else None

    @property
    def _sheets(self) -> NewSheets:
        return sheets_to_make(self._usable) if self._usable is not None else _WITH_SHEETS

    @property
    def _plan(self) -> PagePlan:
        plan = self._count.plan if self._count is not None else None
        return plan or documents_to_rebuild(self._state)

    @property
    def _counts_again(self) -> bool:
        """Whether the pages were not counted, for a reason that can be gone by now."""

        count = self._count
        return self._usable is not None and count is not None and count.can_be_tried_again

    @property
    def _folder(self) -> Path:
        assert self.facts is not None
        return self._state.output_dir or self.facts.folder

    def _show_bar(self) -> None:
        facts = self.facts
        if facts is None or facts.task != self.id:
            return
        ready = rebuild_readiness(
            self._state,
            facts.snapshot,
            self._count,
            asks_newest=facts.asks_newest,
            folder_check=self._folder_issue,
        )
        refusal = (ready.detail or "") if ready.kind == "wrong" else ""
        # Why it can't go on needs the room of the changed options.
        changed = [row for row in self._choices() if row.changed and not refusal]
        named = changed[0] if len(changed) == 1 else None
        button, letter = "Review pages", "" if ready.blocks else "r"
        if ready.way_out is not None:
            button, letter = ready.way_out.label, "w"
        elif self._counts_again:
            button, letter = "Count again", "r"
        self.bar = BarFacts(
            readiness=ready,
            button=button,
            letter=letter,
            way_out=ready.way_out is not None,
            folder_name=f"{place_name(planned_backup_output(self._folder).name)}/",
            place=self._folder,
            refusal=refusal,
            changed=named.label if named else f"{len(changed)} changed options" if changed else "",
            value=named.value if named else "",
        )

    # The passphrase

    def watch_bare(self, bare: bool) -> None:
        if bare:
            # The guide is the paper that this is about.
            self.lit_document = "guide"

    @on(Button.Pressed, ".load")
    def load_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_load_old_sheet()

    @on(Button.Pressed, ".agree")
    def agree_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_print_in_guide()

    @property
    def offers_add(self) -> bool:
        return self.bare

    def add(self) -> None:
        self.action_load_old_sheet()

    def action_load_old_sheet(self) -> None:
        self.post_message(self.SheetsAsked())

    def action_print_in_guide(self) -> None:
        if self._usable is not None:
            self._state.agree_to_print_passphrase(self._usable)
            self.show_task()

    # The files

    def watch_contents(self, contents: FilesInside) -> None:
        self.rows = contents.rows
        # Many files are listed only once their folder is opened.
        self.inside = {} if contents.many else {**contents.listed, "": ()}

    @on(Tree.NodeExpanded)
    def list_folder(self, event: Tree.NodeExpanded[FileRow]) -> None:
        event.stop()
        folder = event.node.data.key if event.node.data is not None else ""
        if folder and folder not in self.inside:
            self.inside = {**self.inside, folder: self.contents.listed.get(folder, ())}

    # The pages

    def _count_again(self) -> None:
        facts, snapshot = self.facts, self._usable
        if facts is None or snapshot is None:
            return
        key = rebuild_count_key(self._state, snapshot, self._settings)
        if key != self._counting or self._counts_again:
            self._counting, self._count = key, None
            self.count_pages(self._state.model_copy(), snapshot, key, facts)

    @work(group="count", exclusive=True, description="Count the pages of the new backup")
    async def count_pages(
        self, state: RebuildTaskState, snapshot: OpenBackupSnapshot, key: Hashable, facts: DeskFacts
    ) -> None:
        count = RebuildCount(problem=BACKUP_NOT_READ)
        with Attempt():
            async with facts.opened.turn:
                run = await asyncio.to_thread(rebuild_to_run, state, facts.folder)
                contents = await ExecutionControl().run_in_thread(partial(self._read, run))
            count = RebuildCount(problem=PAGES_NOT_COUNTED)
            count = await ExecutionControl().run_in_thread(
                partial(self._lay_out, run, snapshot, contents)
            )
        if key == self._counting:
            self._count = count
            self._show_documents()
            self._show_bar()

    def _show_documents(self) -> None:
        counting = self._usable is not None and self._count is None
        self.documents = rebuild_rows(self._plan, self._sheets, counting=counting)
        self.show_page()

    def show_page(self) -> None:
        if self.facts is None:
            return
        pages = {row.kind: row.pages for row in self.documents}
        kind = self.lit_document if self.lit_document in pages else "backup"
        number = 1 if kind in ("sheet", "signing_sheet") else None
        document = DocumentPages(kind=kind, pages=pages[kind], number=number)
        self.draw_page(_drawing(self._state, self._sheets), document)

    def step_print(self, *, design: int = 0, paper: int = 0) -> None:
        if paper:
            step_print_choice(self._state, "paper_size", paper_size_names(), paper)
        else:
            designs = self._settings.available_designs
            step_print_choice(self._state, "design", designs, design)

    # The folder

    def _look_at_the_folder_again(self) -> None:
        facts, state = self.facts, self._state
        if facts is None or facts.source is None:
            return
        # The disk can have changed when the user comes back from another screen.
        wanted = (self._folder, state.backup_folder, facts.visit)
        if wanted != self._looking_at:
            self._looking_at, self._folder_issue = wanted, None
            self.look_at_folder(state.model_copy(), self._folder)

    @work(group="folder", exclusive=True, description="Look at the folder to save in")
    async def look_at_folder(self, state: RebuildTaskState, folder: Path) -> None:
        self._folder_issue = await asyncio.to_thread(self._check_folder, state, folder)
        self._show_bar()

    def change_folder(self) -> None:
        self.ask(Picker("Save the backup in", takes="folders", chosen=self._folder), self._save_in)

    def _save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._state.output_dir = paths[0]
            self.show_task()

    # The options

    def _choices(self) -> tuple[ChoiceRow, ...]:
        assert self.facts is not None
        return rebuild_choices(self._state, self.facts.opened, self._settings)

    def more_options(self) -> None:
        self._options = OptionsDialog(
            "More options",
            "most backups need none of these",
            rows=self._choices,
            step=self._step_option,
            ask=self._ask_for_signatures,
            store=self._store_signatures,
        )
        self.ask(self._options, self._options_closed)

    def _options_closed(self, _answer: None) -> None:
        self._options = None

    def _step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = step_rebuild_choice(self._state, key, step, self._settings)
        self.show_task()
        return issue

    def _ask_for_signatures(self, _key: str) -> DeskDialog[tuple[Path, ...]]:
        assert self.facts is not None
        source = self.facts.opened.source
        return Picker(
            "Read the signatures from",
            takes="files",
            nothing="The backup",
            chosen=(source.signature_text or source.signature_codes) if source else None,
            start=self.facts.folder,
        )

    def _store_signatures(self, _key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        assert self.facts is not None
        self.take_signatures(self.facts.opened, paths)
        return None

    # The run

    def go_on(self) -> None:
        if self.bar.way_out:
            self.change_folder()
        elif self._counts_again:
            self.show_task()
        elif self._review == "no":
            self._review = "asked"
            self._ask_for_review()

    def _ask_for_review(self) -> None:
        facts, snapshot = self.facts, self._usable
        if facts is None or snapshot is None or self.bar.letter != "r" or self._counts_again:
            # The bar says what has to be done first.
            self.workers.cancel_group(self, "approve")
            self._review = "no"
            return
        self.approve(self._state.model_copy(), snapshot, self._plan, facts)

    @work(group="approve", exclusive=True, description="Look once more before the last look")
    async def approve(
        self,
        state: RebuildTaskState,
        snapshot: OpenBackupSnapshot,
        plan: PagePlan,
        facts: DeskFacts,
    ) -> None:
        """Open the last look at what was on screen when the user asked for it."""

        folder = state.output_dir or facts.folder
        self._folder_issue = await asyncio.to_thread(self._check_folder, state, folder)
        self._show_bar()
        if self.bar.way_out:
            self._review = "no"
            return
        run = await self.look_once_more(facts, partial(rebuild_to_run, state, folder))
        if run is None or self.facts is not facts:
            self._review = "no"
        elif self.screen.is_active:
            self._review = "passed on"
            self.post_message(TaskScreen.RunAsked(rebuild_job(run, snapshot, plan, facts)))
        # Else a dialog lies over the desk. It is still asked for, and looked at again after that.

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()
        elif act == "larger_codes":
            self.more_options()


def rebuild_job(
    run: RebuildTaskState, snapshot: OpenBackupSnapshot, plan: PagePlan, facts: DeskFacts
) -> RunJob:
    """What the run screen needs to look at this backup once more and to make it."""

    sheets = sheets_to_make(snapshot)
    return RunJob(
        task="rebuild",
        folder=facts.folder,
        state=run,
        stories=RebuildStories.of(run, snapshot, plan),
        secrets=(run.passphrase,),
        plan=plan,
        draw=_drawing(run, sheets),
        told=frozenset({"REBUILD_STALE_SOURCE_ACCEPTED"}),
        names=rebuilt_names(sheets),
        here=facts.here,
    )


def _drawing(state: RebuildTaskState, sheets: NewSheets) -> Callable[[DocumentPages], Document]:
    """What draws a PDF of this backup, with the design and the paper of now."""

    return partial(_drawn, state.design, state.paper_size, sheets)


def _drawn(design: str, paper_size: str, sheets: NewSheets, document: DocumentPages) -> Document:
    name, place = _SHORT_NAMES[document.kind], None
    if document.number is not None:
        quorum = sheets.signing_key if document.kind == "signing_sheet" else sheets.recovery
        quorum = quorum or RECOMMENDED_RECOVERY
        name = f"{name} {document.number}"
        place = ShardPosition(
            index=document.number,
            total=max(document.number, quorum.total),
            threshold=quorum.required,
        )
    printed = PrintedDocument(document.kind, made_by="rebuild", sheet=place, codes=document.codes)
    return Document(
        kind=document.kind,
        page=page_sketch(design, paper_size, printed, 1, document.pages),
        name=name,
        pages=document.pages,
        holds_passphrase=document.kind == "guide" and sheets.passphrase_is_printed,
    )


__all__ = ["RebuildDocuments", "RebuildPanel", "rebuild_job"]
