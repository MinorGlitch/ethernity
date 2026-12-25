"""Replace sheets: how many new sheets, how many of them open the backup, and how they look."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import ClassVar

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import ListView

from ethernity.app.desk.controls import ValueList, ValueRow
from ethernity.app.desk.dialogs import DeskDialog, OptionsDialog, TaskScreen
from ethernity.app.desk.parts import PanelDocuments, SheetCards, Words, slab_head
from ethernity.app.desk.picker import Picker
from ethernity.app.desk.pictures import Document
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.desk.task_panel import BarFacts, DeskFacts, PrintingPanel
from ethernity.core.execution_control import ExecutionControl
from ethernity.page_sizes import paper_size_display_name
from ethernity.render.types import ShardPosition
from ethernity.tasks.backup_facts import SheetQuorum
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.endings.replace import ReplaceStories
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.open_backup import OpenBackupSnapshot
from ethernity.tasks.page_plan import DocumentPages, PagePlan, document_rows
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.replace_recovery_docs import (
    CountedSheets,
    NewSheets,
    ReplaceRecoveryDocsTaskState,
    about_the_old_sheets,
    check_new_sheets_folder,
    count_new_sheets,
    new_sheets,
    new_sheets_folder,
    replace_choices,
    replace_options,
    replace_readiness,
    replace_to_run,
    step_replace_choice,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_story import task_story
from ethernity.tasks.task_types import require_state

CheckFolder = Callable[[Path], TaskIssue | None]
CountPages = Callable[[ReplaceRecoveryDocsTaskState, NewSheets], CountedSheets]


class SheetValues(ValueList):
    """What is printed, and how many sheets."""

    class ReviewAsked(Message):
        """The user wants to go on. Whatever was changed here before has arrived."""


class ReplacePanel(PrintingPanel):
    """New sheets for the opened backup, or old ones that are printed again.

    What takes time runs beside the UI: ``count`` counts the pages of the sheets, and
    ``check_folder`` looks at the folder to save in. ``approve`` looks at that folder once more
    before the last look opens.
    """

    HAS_OPTIONS: ClassVar[bool] = True

    choices: reactive[tuple[ChoiceRow | str, ...]] = reactive(())
    lit_choice: reactive[str] = reactive("print")
    hint: reactive[str] = reactive("")
    quorum: reactive[SheetQuorum | None] = reactive(None)
    opens_words: reactive[str] = reactive("")
    old_words: reactive[str] = reactive("")

    def __init__(
        self,
        id: str | None = None,
        *,
        check_folder: CheckFolder = check_new_sheets_folder,
        count: CountPages = count_new_sheets,
    ) -> None:
        super().__init__(id=id)
        self._check_folder, self._count = check_folder, count
        self._options: OptionsDialog | None = None
        self._visit = 0
        # What the workers were asked last, and what they found.
        self._counting: object = None
        self._counted: CountedSheets | None = None
        self._looked_at: Path | None = None
        self._folder_issue: TaskIssue | None = None
        self._passed_on = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab sheets"):
            yield slab_head("New sheets")
            yield SheetValues().data_bind(rows=ReplacePanel.choices)
            yield Words(classes="choice-hint").data_bind(words=ReplacePanel.hint)
            yield SheetCards().data_bind(ReplacePanel.quorum)
            yield Words(classes="opens").data_bind(words=ReplacePanel.opens_words)
            yield Words(classes="old").data_bind(words=ReplacePanel.old_words)
        yield self.prints(PanelDocuments())

    # The task

    @property
    def _state(self) -> ReplaceRecoveryDocsTaskState:
        """The task, also while another one is in front."""

        assert self.facts is not None
        states = self.facts.read_states()
        return require_state(states["replace_recovery_docs"], ReplaceRecoveryDocsTaskState)

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        """The opened backup, if it can get new sheets."""

        snapshot = self.facts.snapshot if self.facts is not None else None
        if snapshot is None or snapshot.refusal("replace_recovery_docs") is not None:
            return None
        return snapshot

    @property
    def _sheets(self) -> NewSheets:
        return new_sheets(self._state, self._usable)

    @property
    def _folder(self) -> Path:
        assert self.facts is not None
        return new_sheets_folder(self._state, self.facts.folder)

    def show_task(self) -> None:
        """Show the task as it is now, and start what has to be found out about it."""

        if (facts := self.facts) is None:
            return
        # What was on screen when the user wanted to go on is not what is there now.
        self.workers.cancel_group(self, "approve")
        if facts.visit != self._visit:
            # The disk can have changed since the user went on from here.
            self._visit, self._looked_at, self._passed_on = facts.visit, None, False
        if self._options is not None:
            # Sheets that were chosen in there are read after the choice.
            self._options.rows = self._option_rows()
        if self._usable is None:
            self.bar = BarFacts()
            return
        state, sheets = self._state, self._sheets
        self._show_choices(sheets)
        self.design_words = state.design.title()
        self.paper_words = paper_size_display_name(state.paper_size)
        self._count_again(sheets)
        self._show_documents()
        self._look_again()
        self._show_bar()

    def _after(self, issue: TaskIssue | None) -> None:
        """Show what a choice has changed, and why it was refused."""

        if issue is not None:
            self.tell(issue.message)
        self.show_task()

    def _show_bar(self) -> None:
        if self._usable is None:
            return
        ready = self._readiness()
        button, letter = "Review pages", "" if ready.blocks or ready.kind == "counting" else "r"
        if ready.way_out is not None:
            button, letter = ready.way_out.label, "w"
        elif ready.kind == "counting":
            button = "Counting pages"
        changed = [row for row in self._option_rows() if row.changed]
        only = changed[0] if len(changed) == 1 else None
        self.bar = BarFacts(
            readiness=ready,
            folder_name=f"{self._folder.name}/",
            place=self._folder.parent,
            button=button,
            letter=letter,
            way_out=ready.way_out is not None,
            refusal=(ready.detail or "") if ready.way_out is not None else "",
            changed=only.label if only else f"{len(changed)} changed" if changed else "",
            value=only.value if only else "",
        )

    def _readiness(self) -> Readiness:
        asks_newest = self.facts is not None and self.facts.asks_newest
        return replace_readiness(
            self._sheets, self._counted, self._folder_issue, asks_newest=asks_newest
        )

    # The sheets

    def _show_choices(self, sheets: NewSheets) -> None:
        assert self.facts is not None
        rows: list[ChoiceRow | str] = []
        for row in replace_choices(self._state, self.facts.opened):
            rows += [row, ""]
        self.choices = tuple(rows[:-1])
        self._show_hint()
        self.quorum = sheets.recovery.quorum if sheets.recovery is not None else None
        # Beside the pages there is room for four sheets of the usual size.
        self.set_class(self.quorum is not None and self.quorum.total > 4, "-many-sheets")
        # What opens a new backup opens this one too.
        opens = task_story("backup", self.quorum).lines[1]
        self.opens_words = opens if self.quorum is not None else ""
        self.old_words = about_the_old_sheets(sheets)

    @on(ListView.Highlighted, "SheetValues")
    def look_at_choice(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, ValueRow):
            self.lit_choice = event.item.choice.key

    def watch_lit_choice(self) -> None:
        self._show_hint()

    def _show_hint(self) -> None:
        rows = (row for row in self.choices if not isinstance(row, str))
        self.hint = next((row.hint or "" for row in rows if row.key == self.lit_choice), "")

    @on(ValueRow.Changed)
    def change_sheets(self, event: ValueRow.Changed) -> None:
        event.stop()
        self._after(self._step(event.choice.key, event.step))

    @on(ValueRow.Picked)
    def ask_for_old_sheets(self, event: ValueRow.Picked) -> None:
        """Only a set of which enough sheets are loaded can be printed again."""

        event.stop()
        self.post_message(self.SheetsAsked())

    def _step(self, key: str, step: int) -> TaskIssue | None:
        assert self.facts is not None
        return step_replace_choice(self._state, self.facts.opened, key, step)

    # The pages

    def _count_again(self, sheets: NewSheets) -> None:
        state = self._state
        wanted = (sheets, state.design, state.paper_size, state.config_path, self._usable)
        if wanted != self._counting:
            self._counting, self._counted = wanted, None
            self.count_pages(state.model_copy(), sheets)

    @work(group="count", exclusive=True, description="Count the pages of the new sheets")
    async def count_pages(self, state: ReplaceRecoveryDocsTaskState, sheets: NewSheets) -> None:
        counting = partial(self._count, state, sheets)
        self._counted = await ExecutionControl().run_in_thread(counting)
        self._show_documents()
        self._show_bar()

    def _show_documents(self) -> None:
        self.documents = document_rows(self._plan, counting=self._counted is None)
        self.show_page()

    @property
    def _plan(self) -> PagePlan:
        return self._counted.plan if self._counted is not None else self._sheets.plan()

    def show_page(self) -> None:
        if self._usable is None:
            return
        documents = self._plan.documents
        lit = next((each for each in documents if each.kind == self.lit_document), documents[0])
        self.draw_page(_drawing(self._state, self._sheets), lit)

    def step_print(self, *, design: int = 0, paper: int = 0) -> None:
        assert self.facts is not None
        if paper:
            self._state.next_paper()
        else:
            settings = require_state(self.facts.read_states()["settings"], SettingsTaskState)
            self._state.step_design(settings.available_designs, design)

    # The folder

    def _look_again(self) -> None:
        if (folder := self._folder) != self._looked_at:
            self._looked_at, self._folder_issue = folder, None
            self.look_at_folder(folder)

    @work(group="folder", exclusive=True, description="Look at the folder for the new sheets")
    async def look_at_folder(self, folder: Path) -> None:
        self._folder_issue = await asyncio.to_thread(self._check_folder, folder)
        self._show_bar()

    def change_folder(self) -> None:
        folder = self._folder
        picker = Picker("Save the new sheets as", takes="save", chosen=folder, name=folder.name)
        self.ask(picker, self._save_as)

    def _save_as(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self._state.output_dir = paths[0]
            self.show_task()

    # The options

    def _option_rows(self) -> tuple[ChoiceRow, ...]:
        assert self.facts is not None
        return replace_options(self._state, self.facts.opened)

    def more_options(self) -> None:
        self._options = OptionsDialog(
            "More options",
            "most backups need none of these",
            rows=self._option_rows,
            step=self._step_option,
            ask=self._ask_for_signing_sheets,
            store=self._take_signing_sheets,
        )
        self.ask(self._options, self._options_closed)

    def _options_closed(self, _answer: None) -> None:
        self._options = None

    def _ask_for_signing_sheets(self, _key: str) -> DeskDialog[tuple[Path, ...]]:
        assert self.facts is not None
        return Picker(
            "Load signing-key sheets", takes="files", several=True, start=self.facts.folder
        )

    def _take_signing_sheets(self, _key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        assert self.facts is not None
        self.facts.opened.load_sheets(paths, signing_key=True)
        self.post_message(self.BackupChanged())
        return None

    def _step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = self._step(key, step)
        # The bar is in view behind the dialog.
        self.show_task()
        return issue

    # The run

    def go_on(self) -> None:
        if self.bar.way_out:
            self.change_folder()
        else:
            # A value that was changed in the same instant comes from the list. This goes the same
            # way, behind it.
            self.query_one(SheetValues).post_message(SheetValues.ReviewAsked())

    @on(SheetValues.ReviewAsked)
    def ask_for_review(self, event: SheetValues.ReviewAsked) -> None:
        event.stop()
        facts, snapshot = self.facts, self._usable
        if facts is not None and snapshot is not None and not self._passed_on:
            self.approve(facts, snapshot, self._state.model_copy(), self._sheets)

    @work(group="approve", exclusive=True, description="Look once more before the new sheets")
    async def approve(
        self,
        facts: DeskFacts,
        snapshot: OpenBackupSnapshot,
        state: ReplaceRecoveryDocsTaskState,
        sheets: NewSheets,
    ) -> None:
        """Open the last look at what was on screen when the user asked for it."""

        folder = new_sheets_folder(state, facts.folder)
        self._folder_issue = await asyncio.to_thread(self._check_folder, folder)
        if (counted := self._counted) is None:
            counted = await ExecutionControl().run_in_thread(partial(self._count, state, sheets))
        self._show_bar()
        readiness = replace_readiness(
            sheets, counted, self._folder_issue, asks_newest=facts.asks_newest
        )
        if readiness.blocks:
            self.tell(readiness.detail or readiness.words)
            return
        run = await self.look_once_more(
            facts, partial(replace_to_run, state, snapshot, facts.folder)
        )
        if run is not None and self.facts is facts:
            self._passed_on = True
            self.post_message(TaskScreen.RunAsked(replace_job(run, sheets, counted, facts)))

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()


def replace_job(
    run: ReplaceRecoveryDocsTaskState, sheets: NewSheets, counted: CountedSheets, facts: DeskFacts
) -> RunJob:
    """What the run screen needs to ask about these sheets and to make them.

    ``run`` is what ``replace_to_run`` made.
    """

    backup_id = facts.snapshot.backup_id if facts.snapshot is not None else None
    stories = ReplaceStories.of(run, sheets, pages=counted.plan.pages, backup_id=backup_id or "")
    return RunJob(
        task="replace_recovery_docs",
        folder=facts.folder,
        state=run,
        stories=stories,
        secrets=(run.passphrase,),
        plan=counted.plan,
        draw=_drawing(run, sheets),
        # The answer that was just given, and that no signing-key sheets are made: the list of the
        # sheets shows it, and nothing is wrong with either.
        told=frozenset(
            {"REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED", "REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF"}
        ),
        places=(stories.folder,),
        here=facts.here,
    )


def _drawing(
    state: ReplaceRecoveryDocsTaskState, sheets: NewSheets
) -> Callable[[DocumentPages], Document]:
    """What draws one of these sheets, with the design and the paper of now."""

    return partial(_drawn, state.design, state.paper_size, sheets)


def _drawn(design: str, paper_size: str, sheets: NewSheets, sheet: DocumentPages) -> Document:
    is_key = sheet.kind == "signing_sheet"
    printed, number = sheets.signing if is_key else sheets.recovery, sheet.number or 1
    position = None
    if printed is not None:
        quorum = printed.quorum
        position = ShardPosition(index=number, total=quorum.total, threshold=quorum.required)
    document = PrintedDocument(sheet.kind, "replace_recovery_docs", sheet=position)
    return Document(
        kind=sheet.kind,
        page=page_sketch(design, paper_size, document, 1, sheet.pages),
        name=f"KEY SHARD {number}" if is_key else f"SHARD {number}",
        pages=sheet.pages,
    )


__all__ = ["ReplacePanel", "SheetValues", "replace_job"]
