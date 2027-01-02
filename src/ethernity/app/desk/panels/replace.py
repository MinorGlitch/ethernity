"""Choose which shards to print for the opened backup."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.reactive import var
from textual.widgets import ListView

from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.opening.open_backup import OpenBackupSnapshot
from ethernity.app.desk.panels.print_task import PrintPanel
from ethernity.app.desk.panels.replace_ending import ReplaceStories
from ethernity.app.desk.panels.replace_facts import (
    CountedSheets,
    NewSheets,
    SheetChoices,
    about_the_old_sheets,
    check_new_sheets_folder,
    count_new_sheets,
    new_sheets,
    new_sheets_folder,
    replace_choices,
    replace_readiness,
    replace_to_run,
    step_replace_choice,
)
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import document_rows
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.task_story import what_opens_it
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import ValueList, ValueRow
from ethernity.app.desk.widgets.dialogs import DeskDialog
from ethernity.app.desk.widgets.parts import BarButton, SheetCards, Words, slab_head
from ethernity.app.desk.widgets.picker import Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.issues import JobIssue

if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk


class SheetValues(ValueList):
    class ReviewAsked(Message):
        """Queued behind any shard edit made in the same keystroke batch."""


class ReplacePanel(PrintPanel[ReplacementRecoveryRequest, CountedSheets]):
    NEEDS_COUNT: ClassVar[bool] = True

    choices: var[SheetChoices] = var(SheetChoices(NewSheets(None), (), ()), init=False)
    lit_choice = var("print")
    hint = var("")

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id)
        self._values = SheetValues()
        self._cards = SheetCards()
        self._opens = Words(classes="opens")
        self._old = Words(classes="old")
        self._preview = PrintPreview()

    def compose(self) -> ComposeResult:
        with Vertical(classes="slab sheets"):
            yield slab_head("New shards")
            yield self._values
            yield Words(classes="choice-hint").data_bind(words=ReplacePanel.hint)
            yield self._cards
            yield self._opens
            yield self._old
        yield self._preview

    def current_request(self) -> ReplacementRecoveryRequest:
        return self.desk.tasks.replace_recovery_docs

    @property
    def _usable(self) -> OpenBackupSnapshot | None:
        snapshot = self.desk.opened.snapshot
        if snapshot is None or snapshot.refusal("replace_recovery_docs") is not None:
            return None
        return snapshot

    @property
    def _folder(self) -> Path:
        return new_sheets_folder(self.request, self.desk.folder)

    def watch_request(self) -> None:
        state, snapshot = self.request, self._usable
        self.choices = replace_choices(state, self.desk.opened, self.desk.tasks.replace_edits)
        if snapshot is None:
            self.cancel_review()
            return
        self.layout_key = (
            self.choices.sheets,
            state.design,
            state.paper_size,
            state.config_path,
            snapshot,
        )
        folder = self._folder
        self.look_at_folder(
            folder, partial(check_new_sheets_folder, folder), self.take_folder_issue
        )

    def watch_choices(self, choices: SheetChoices) -> None:
        self._values.rows = tuple(item for row in choices.rows for item in (row, ""))[:-1]
        sheets = choices.sheets
        quorum = sheets.recovery.quorum if sheets.recovery else None
        self._cards.quorum = quorum
        self.set_class(quorum is not None and quorum.total > 4, "-many-sheets")
        self._opens.words = what_opens_it(quorum) if quorum else ""
        self._old.words = about_the_old_sheets(sheets)

    @on(ListView.Highlighted, "SheetValues")
    def look_at_choice(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, ValueRow):
            self.lit_choice = event.item.choice.key

    def compute_hint(self) -> str:
        return next((row.hint or "" for row in self.choices.rows if row.key == self.lit_choice), "")

    @on(ValueRow.Picked)
    def ask_for_old_sheets(self, event: ValueRow.Picked) -> None:
        event.stop()
        self.post_message(self.SheetsAsked())

    async def count_pages(
        self, state: ReplacementRecoveryRequest, snapshot: OpenBackupSnapshot
    ) -> CountedSheets:
        return await ExecutionControl().run_in_thread(
            partial(count_new_sheets, state, new_sheets(state, snapshot))
        )

    def show_preview(self) -> None:
        count = self.count
        plan = count.plan if count else self.choices.sheets.plan()
        self._preview.show_plan(
            document_rows(plan, counting=count is None),
            plan.documents,
            _drawing(self.request, self.choices.sheets),
        )

    @property
    def _readiness(self) -> Readiness:
        return replace_readiness(
            self.choices.sheets,
            self.count,
            self.folder_issue,
            asks_newest=self.desk.opened.asks_newest("replace_recovery_docs"),
        )

    def show_bar(self) -> None:
        if self._usable is None:
            self.show_actions(None, button=BarButton(), folder_name="", place=None, options=())
            return
        ready = self._readiness
        refusal = (ready.detail or "") if ready.way_out is not None else ""
        self.show_actions(
            ready,
            folder_name=f"{self._folder.name}/",
            place=self._folder.parent,
            refusal=refusal,
            options=() if refusal else self.option_rows(),
        )

    def change_folder(self) -> None:
        folder = self._folder
        self.desk.ask(
            Picker("Save the new shards as", takes="save", chosen=folder, name=folder.name),
            self.save_in,
        )

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        return self.choices.options

    def step_option(self, key: str, step: int) -> JobIssue | None:
        with self.edit() as state:
            return step_replace_choice(
                state, self.desk.opened, self.desk.tasks.replace_edits, key, step
            )

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        return Picker(
            "Load signing-key shards", takes="files", several=True, start=self.desk.folder
        )

    def store_option(self, key: str, paths: tuple[Path, ...]) -> JobIssue | None:
        self.desk.opened.load_sheets(paths, signing_key=True)
        self.post_message(self.BackupChanged())
        return None

    def ask_for_review(self) -> None:
        self._values.post_message(SheetValues.ReviewAsked())

    @on(SheetValues.ReviewAsked)
    def go_on_with_the_values(self, event: SheetValues.ReviewAsked) -> None:
        event.stop()
        if self._usable is not None:
            super().ask_for_review()

    async def last_look(self) -> RunJob | None:
        snapshot, counted, sheets = self._usable, self.count, self.choices.sheets
        if snapshot is None or counted is None:
            return None
        run = await self.look_once_more(
            partial(check_new_sheets_folder, self._folder),
            self.take_folder_issue,
            partial(replace_to_run, self.request.model_copy(), snapshot, self.desk.folder),
        )
        return replace_job(run, sheets, counted, self.desk) if run is not None else None

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        if act == "choose_folder":
            self.change_folder()


def replace_job(
    run: ReplacementRecoveryRequest, sheets: NewSheets, counted: CountedSheets, desk: OpenDesk
) -> RunJob:
    """What the run screen needs to ask about these sheets and to make them.

    ``run`` is what ``replace_to_run`` made.
    """

    backup_id = desk.opened.snapshot.backup_id if desk.opened.snapshot is not None else None
    stories = ReplaceStories.of(run, sheets, pages=counted.plan.pages, backup_id=backup_id or "")
    return RunJob(
        task="replace_recovery_docs",
        folder=desk.folder,
        state=run,
        stories=stories,
        secrets=(run.inputs.passphrase,),
        plan=counted.plan,
        draw=_drawing(run, sheets),
        # The answer that was just given, and that no signing-key sheets are made: the list of the
        # sheets shows it, and nothing is wrong with either.
        told=frozenset(
            {"REPLACE_RECOVERY_STALE_SOURCE_ACCEPTED", "REPLACE_RECOVERY_SIGNING_KEY_RECOVERY_OFF"}
        ),
        places=(stories.folder,),
        here=desk.here,
    )


def _drawing(state: ReplacementRecoveryRequest, sheets: NewSheets) -> DrawPage:
    """What draws one of these sheets, with the design and the paper of now."""

    return DrawPage(
        state.design,
        state.paper_size,
        "replace_recovery_docs",
        recovery=sheets.recovery.quorum if sheets.recovery else None,
        signing=sheets.signing.quorum if sheets.signing else None,
    )


__all__ = ["ReplacePanel", "SheetValues", "replace_job"]
