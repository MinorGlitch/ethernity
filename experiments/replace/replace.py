"""One Textual widget for Replace. Its output is a request ready for confirmation."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.reactive import var
from textual.widgets import ListView

from ethernity.app.desk.panels.replace_facts import (
    CountedSheets,
    NewSheets,
    SheetChoices,
    about_the_old_sheets,
    check_new_sheets_folder,
    count_new_sheets,
    new_sheets_folder,
    replace_choices,
    replace_readiness,
    replace_to_run,
    step_replace_choice,
)
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import PagePlan, document_rows
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.task_story import what_opens_it
from ethernity.app.desk.widgets.controls import ValueList, ValueRow
from ethernity.app.desk.widgets.dialogs import OptionsDialog
from ethernity.app.desk.widgets.parts import BarButton, SheetCards, Words, slab_head
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl, OperationCancelled
from ethernity.jobs.replace.request import ReplacementRecoveryRequest as Request
from ethernity.jobs.shared.issues import TaskIssue

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk


class SheetValues(ValueList):
    class ReviewAsked(Message):
        """Travel through the same queue as the last arrow press."""


class ReplacePanel(Vertical):
    desk: OpenDesk
    is_changing = False  # Edits are synchronous. Only reads run in the background.

    class LoadShards(Message):
        def __init__(self, signing: tuple[Path, ...] | None = None) -> None:
            super().__init__()
            self.signing = signing

    class Prepared(Message):
        def __init__(
            self, request: Request, sheets: NewSheets, plan: PagePlan, draw: DrawPage
        ) -> None:
            super().__init__()
            self.request, self.sheets, self.plan, self.draw = request, sheets, plan, draw

    page_inputs: var[object] = var(None, init=False)
    destination: var[tuple[Path, int] | None] = var(None, init=False)
    choices: var[SheetChoices] = var(SheetChoices(NewSheets(None), (), ()), init=False)
    count: var[CountedSheets | None] = var(None, init=False, always_update=True)
    problem: var[TaskIssue | None] = var(None, init=False)
    highlighted = var("print")
    hint = var("")

    def __init__(self, id: str) -> None:
        super().__init__(id=id)
        self.values = SheetValues()
        self.cards = SheetCards()
        self.opens = Words(classes="opens")
        self.old = Words(classes="old")
        self.preview = PrintPreview()
        self.options: OptionsDialog | None = None
        self.measured = asyncio.Event()
        self.pending = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab sheets"):
            yield slab_head("New shards")
            yield self.values
            yield Words(classes="choice-hint").data_bind(words=ReplacePanel.hint)
            yield self.cards
            yield self.opens
            yield self.old
        yield self.preview

    @property
    def request(self) -> Request:
        return self.desk.tasks.replace_recovery_docs

    def activate(self, *, resumed: bool = False) -> None:
        """Read the job after a visit or an edit. Textual compares each input independently."""
        if self.desk.tab != self.id:
            return
        state, opened = self.request, self.desk.opened
        self.choices = replace_choices(state, opened)
        if self.desk.stage != self.id:
            self.cancel_review()
        else:
            self.destination = new_sheets_folder(state, self.desk.folder), self.desk.visit
            self.page_inputs = (
                self.choices.sheets,
                state.design,
                state.paper_size,
                state.config_path,
                opened.snapshot,
            )
            if self.pending:
                self.prepare()
        self.show_bar()

    def watch_choices(self, value: SheetChoices) -> None:
        self.values.rows = tuple(v for row in value.rows for v in (row, ""))[:-1]
        recovery = value.sheets.recovery
        quorum = recovery.quorum if recovery else None
        self.cards.quorum = quorum
        self.opens.words = what_opens_it(quorum) if quorum else ""
        self.old.words = about_the_old_sheets(value.sheets)
        self.set_class(bool(quorum and quorum.total > 4), "-many-sheets")
        if self.options:
            self.options.rows = value.options

    @on(ListView.Highlighted, "SheetValues")
    def highlight(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, ValueRow):
            self.highlighted = event.item.choice.key

    def compute_hint(self) -> str:
        return next((r.hint or "" for r in self.choices.rows if r.key == self.highlighted), "")

    @on(ValueRow.Picked)
    def load(self, event: ValueRow.Picked) -> None:
        event.stop()
        self.post_message(self.LoadShards())

    @on(ValueRow.Changed)
    def change(self, event: ValueRow.Changed) -> None:
        event.stop()
        if issue := self.step(event.choice.key, event.step):
            self.desk.tell(issue.message)

    def step(self, key: str, step: int) -> TaskIssue | None:
        issue = step_replace_choice(self.request, self.desk.opened, key, step)
        self.activate()
        return issue

    @on(PrintPreview.Step)
    def print_step(self, event: PrintPreview.Step) -> None:
        step_print_choice(self.request, self.desk.tasks.settings, event.field, event.step)
        self.activate()

    def more_options(self) -> None:
        if not self.screen.is_active:
            return

        def load_key(key: str, paths: tuple[Path, ...]) -> None:
            self.post_message(self.LoadShards(paths))

        self.options = OptionsDialog(
            "More options",
            "most backups need none of these",
            rows=lambda: self.choices.options,
            step=self.step,
            ask=lambda key: Picker(
                "Load signing-key shards", takes="files", several=True, start=self.desk.folder
            ),
            store=load_key,
        )
        self.desk.ask(self.options, self.close_options)

    def close_options(self, answer: None) -> None:
        self.options = None

    def change_folder(self) -> None:
        folder = new_sheets_folder(self.request, self.desk.folder)

        def save(paths: tuple[Path, ...] | None) -> None:
            if paths:
                self.request.output_dir = paths[0]
                self.activate()

        self.desk.ask(
            Picker("Save the new shards as", takes="save", chosen=folder, name=folder.name), save
        )

    def go_on_after(self, ending: object, act: str) -> None:
        if act == "choose_folder":
            self.change_folder()

    def watch_destination(self, target: tuple[Path, int]) -> None:
        self.set_reactive(ReplacePanel.problem, None)
        self.check(target[0])

    def watch_problem(self) -> None:
        self.show_bar()

    @work(group="folder", exclusive=True)
    async def check(self, path: Path) -> None:
        self.problem = await ExecutionControl().run_in_thread(
            partial(check_new_sheets_folder, path)
        )

    def watch_page_inputs(self) -> None:
        state, sheets = self.request, self.choices.sheets
        self.drawing = DrawPage(
            state.design,
            state.paper_size,
            "replace_recovery_docs",
            recovery=sheets.recovery.quorum if sheets.recovery else None,
            signing=sheets.signing.quorum if sheets.signing else None,
        )
        self.measured.clear()
        self.count = None
        self.measure(state.model_copy(), sheets)

    @work(group="count", exclusive=True)
    async def measure(self, state: Request, sheets: NewSheets) -> None:
        self.count = await ExecutionControl().run_in_thread(
            partial(count_new_sheets, state, sheets)
        )
        self.measured.set()

    def watch_count(self, count: CountedSheets | None) -> None:
        if count:
            if count.can_be_tried_again:
                self.set_reactive(ReplacePanel.page_inputs, None)
            self.show_bar()
        plan = count.plan if count else self.choices.sheets.plan()
        self.preview.show_plan(
            document_rows(plan, counting=count is None), plan.documents, self.drawing
        )

    @property
    def readiness(self) -> Readiness:
        return replace_readiness(
            self.choices.sheets,
            self.count,
            self.problem,
            asks_newest=self.desk.opened.asks_newest("replace_recovery_docs"),
        )

    def show_bar(self) -> None:
        desk = self.desk
        if desk.tab != self.id:
            return
        if desk.stage != self.id or self.destination is None:
            desk.show_actions(None, BarButton(), "", None, (), "")
            return
        folder = self.destination[0]
        ready = self.readiness
        refusal = ready.detail if ready.way_out else ""
        if ready.way_out:
            button = BarButton(ready.way_out.label, "w", self.change_folder)
        elif ready.blocks:
            button = BarButton("Review pages")
        elif ready.kind == "counting":
            button = BarButton("Counting pages")
        else:
            button = BarButton("Review pages", "r", self.ask)
        desk.show_actions(
            ready,
            button,
            f"{folder.name}/",
            folder.parent,
            () if refusal else self.choices.options,
            refusal or "",
        )

    def ask(self) -> None:
        self.values.post_message(SheetValues.ReviewAsked())

    @on(SheetValues.ReviewAsked)
    def review(self, event: SheetValues.ReviewAsked) -> None:
        event.stop()
        if self.desk.stage == self.id and not self.pending and not self.readiness.blocks:
            self.pending = True
            self.prepare()

    def cancel_review(self) -> None:
        self.pending = False
        self.workers.cancel_group(self, "approve")

    @work(group="approve", exclusive=True)
    async def prepare(self) -> None:
        """One press follows edits. A new edit replaces only the in-flight review."""
        await self.measured.wait()
        if self.readiness.blocks:
            self.pending = False
            return
        assert self.destination is not None and self.count is not None
        folder, plan = self.destination[0], self.count.plan
        state = self.request.model_copy()
        desk = self.desk
        opened = desk.opened
        snapshot = opened.snapshot
        assert snapshot is not None
        control = ExecutionControl()
        issue = await control.run_in_thread(partial(check_new_sheets_folder, folder))
        if snapshot is not opened.snapshot or not desk.is_active:
            return
        if issue and issue.severity == "error":
            self.pending = False
            self.problem = issue
            return
        try:
            async with opened.turn:
                approved = await control.run_in_thread(
                    partial(replace_to_run, state, snapshot, desk.folder)
                )
        except (Exception, OperationCancelled):
            self.pending = False
            desk.tell("The pages can't be read. Is their drive still connected?")
            return
        if (
            snapshot is opened.snapshot
            and desk.is_active
            and self.pending
            and not self.readiness.blocks
        ):
            self.pending = False
            self.post_message(self.Prepared(approved, self.choices.sheets, plan, self.drawing))
