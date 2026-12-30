"""New backup. The request belongs to the desk, the file browser owns its view."""

from __future__ import annotations

import asyncio
from collections import deque
from functools import partial
from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import ListView, Tree

from ethernity.app.desk.execution.backup_ending import BackupStories
from ethernity.app.desk.execution.endings import StoryAct, place_name
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.file_rows import can_be_marked
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.printing.drawing import backup_drawing
from ethernity.app.desk.printing.page_plan import (
    BackupCount,
    backup_count_key,
    count_backup,
    document_rows,
    documents_to_make,
)
from ethernity.app.desk.readiness import (
    Readiness,
    backup_readiness,
    is_counting,
    review_waits_for_count,
    with_backup_count,
)
from ethernity.app.desk.screens import backup_choices
from ethernity.app.desk.screens.backup_files import FilePane
from ethernity.app.desk.task_story import what_opens_it
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.controls import FileTree, ValueList, ValueRow
from ethernity.app.desk.widgets.dialogs import (
    Masthead,
    OptionsDialog,
    PassphraseDialog,
    ReviewRequest,
    TaskScreen,
)
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.parts import (
    BarButton,
    ReviewBar,
    SavePlace,
    SheetCards,
    Words,
    slab_head,
)
from ethernity.app.desk.widgets.picker import FolderLine, Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.shared.file_scan import measure_inputs
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.output_checks import check_save_folder


class KeyValues(ValueList):
    BINDINGS = [
        Binding("p", "screen.own_passphrase(True)", "use my own passphrase"),
        Binding("p", "screen.own_passphrase(False)", "make one for me"),
    ]


class KeyPanel(Vertical):
    def __init__(self) -> None:
        self.cards = SheetCards()
        self.summary = Words()
        self.warning = Words(classes="warning")
        self.values = KeyValues()
        self.hint = Words(classes="hint")
        description = Vertical(self.summary, self.warning, classes="opens-words")
        super().__init__(
            slab_head("Key"),
            Horizontal(
                Vertical(self.cards, description, classes="opens"),
                Vertical(self.values, self.hint, classes="values"),
            ),
            classes="slab key",
        )

    def show_choices(self, tasks: TaskModels) -> None:
        state = tasks.backup
        quorum = state.facts().recovery
        self.screen.set_class(quorum is None, "-no-sheets")
        self.cards.quorum = quorum
        self.summary.words = what_opens_it(quorum)
        self.warning.words = (
            ""
            if quorum
            else " ".join(w.message for w in state.warnings() if w.section == "recovery")
        )
        rows = backup_choices.key_rows(state, tasks.settings)
        self.values.rows = (*rows[:2], "", *rows[2:])
        self.call_after_refresh(self.explain)

    @on(ListView.Highlighted, "KeyValues")
    def explain(self) -> None:
        item = self.values.highlighted_child
        self.hint.words = (item.choice.hint or "") if isinstance(item, ValueRow) else ""


def _edit_files(
    request: BackupRequest, paths: tuple[Path, ...], include: bool | None
) -> TaskIssue | None:
    for path in paths:
        add = include if include is not None else request.mark_state(path) != "yes"
        issue = request.mark(path) if add else request.unmark(path)
        if issue:
            return issue
    return None


def _check(request: BackupRequest, count: BackupCount) -> Readiness:
    folder = request.destination().parent
    return backup_readiness(request, count, check_save_folder(folder))


class Backup(TaskScreen):
    AUTO_FOCUS = "BackupFiles"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (120, "-usual"), (150, "-wide")]
    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("w", "change_folder", "change folder"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "close_find", "close find", key_display="esc"),
        Binding("escape", "leave", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
        Binding("r", "review", "review pages", show=False),
        Binding("x", "leave_out", "leave out", show=False),
        Binding("b", "biggest(True)", "biggest", show=False),
        Binding("b", "biggest(False)", "back to folders", show=False),
    ]

    class AfterMarks(Message):
        """Route both actions through the tree, behind any mark from the same key burst."""

        def __init__(self, *, leave: bool) -> None:
            super().__init__()
            self.leave = leave

    def __init__(self, tasks: TaskModels) -> None:
        super().__init__(tasks)
        self.files = FilePane(tasks)
        self.where = FolderLine(classes="where")
        self.keys = KeyPanel()
        self.preview = PrintPreview(planned=True, tell=self.tell)
        self.place = SavePlace()
        self.bar = ReviewBar(self.place)
        self.review = ReviewRequest()
        self.edits: deque[tuple[tuple[Path, ...], bool | None]] = deque()
        self.leaving = False
        self.kept = KeptSize()
        self.count = BackupCount(key="")
        self.last: BackupCount | None = None
        self.checked: Readiness | None = None

    def compose(self) -> ComposeResult:
        yield Masthead("New backup")
        yield self.where
        yield Horizontal(
            Vertical(self.files, self.keys, classes="left"), self.preview, classes="panels"
        )
        yield self.bar
        yield KeyRow()

    def on_mount(self) -> None:
        self.watch(self.files, "folder", self._show_folder)
        self.watch(self.files, "view", self._button, init=False)

    def _show_folder(self, folder: Path) -> None:
        self.where.folder = self.place.shown_folder = folder

    @property
    def just_changed(self) -> str:
        return "a change of the files" if self.edits else ""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        allowed = super().check_action(action, parameters)
        if not allowed:
            return allowed
        view = self.files.view
        if action == "own_passphrase":
            return parameters != (self.tasks.backup.passphrase is not None,)
        if action == "leave_out":
            return bool(
                self.checked and self.checked.way_out and self.checked.way_out.key == "leave_out"
            )
        if action == "biggest":
            return (
                view != "folders"
                if parameters == (False,)
                else view == "folders" and self.files.large
            )
        if action == "find":
            return view == "biggest" or (view == "folders" and self.files.large)
        if action == "add":
            return view == "folders"
        if action in ("leave", "close_find"):
            return (view == "find") == (action == "close_find")
        return allowed

    def on_screen_resume(self) -> None:
        if self.review.resume():
            # The files may have changed during review or execution.
            self.kept.forget()
            self.count = BackupCount(key="")
        self.show_task()

    def show_task(self) -> None:
        """Start one destination check per edit. Counting depends on fewer fields."""
        state = self.tasks.backup
        self.keys.show_choices(self.tasks)
        target = state.destination()
        self.place.place = target.parent
        self.bar.destination(
            f"{place_name(target.folder_name)}/",
            backup_choices.option_rows(state, self.tasks.settings),
        )
        self.checked = None
        snapshot = state.model_copy(deep=True)
        key = backup_count_key(state)
        if key != self.count.key:
            self.count = BackupCount(key=key)
            self._count(snapshot, key)
            self.files.measure_folders()
        # With no files, design and paper change the preview but leave the count key alone.
        self._display_count(self.count)
        self._validate(snapshot, self.count)
        self.refresh_bindings()

    @work(exclusive=True, group="readiness", description="Check the backup destination")
    async def _validate(self, request: BackupRequest, count: BackupCount) -> None:
        checked = await asyncio.to_thread(_check, request, count)
        self.checked = checked if self.count is count else with_backup_count(checked, self.count)
        self._status()

    @work(group="count", exclusive=True, description="Count the pages")
    async def _count(self, request: BackupRequest, key: str) -> None:
        control = ExecutionControl()
        size = None
        if request.marked:
            size = await control.run_in_thread(partial(measure_inputs, request.marked))
            self._display_count(BackupCount(key=key, measure=size))
        calculate = partial(count_backup, request, measured=size, kept=self.kept)
        self._display_count(await control.run_in_thread(calculate))

    def _display_count(self, result: BackupCount) -> None:
        state = self.tasks.backup
        if result.key != self.count.key:
            return
        self.count = result
        counting = is_counting(state, result)
        if not counting:
            self.last = result
        self.files.show_count(result)
        plan = result.plan or documents_to_make(state)
        self.preview.show_plan(
            document_rows(plan, counting=counting),
            plan.documents,
            backup_drawing(state, label="group"),
        )
        if self.checked is not None:
            self.checked = with_backup_count(self.checked, result)
            self._status()

    def _status(self) -> None:
        ready = self.checked
        if ready is None:
            return
        fix = ready.way_out
        if fix and fix.key == "show_biggest":
            self.files.large = True
        show_detail = ready.kind == "wrong" and (not fix or fix.key == "change_folder")
        self.place.refusal = (ready.detail or "") if show_detail else ""
        self.bar.show_readiness(ready, self.place.refusal)
        self._button()
        self.refresh_bindings()

        if not self.review.pending or self.edits or self.leaving:
            return
        state = self.tasks.backup
        if review_waits_for_count(state, self.count, self.last):
            return
        if ready.blocks:
            self.review.cancel()
            self.tell(ready.detail or ready.words)
            if not state.marked:
                self.files.browser.focus()
        else:
            self.review.submit(self, backup_job(state, self.count, self.files.folder))

    @on(Tree.NodeHighlighted)
    def _button(self) -> None:
        fix = self.checked.way_out if self.checked else None
        if not fix:
            if review_waits_for_count(self.tasks.backup, self.count, self.last):
                button = BarButton("Counting pages", "", self.action_review)
            else:
                key = "" if self.files.view == "find" else "r"
                button = BarButton("Review pages", key, self.action_review)
        elif fix.key == "leave_out":
            button = BarButton(fix.label, "x", self.action_leave_out)
        elif fix.key == "change_folder":
            button = BarButton(fix.label, "w", self.action_change_folder)
        elif self.files.view != "biggest":
            button = BarButton(fix.label, "b", self.action_biggest)
        else:
            row = self.files.browser.lit_row
            if row and row.marked == "no":
                button = BarButton("Next marked file", "", self._reduce)
            else:
                button = BarButton("Leave it out", "space", self._reduce)
        self.bar.button.choice = button

    def _reduce(self) -> None:
        tree = self.files.browser
        row = tree.lit_row
        if row is None:
            return
        if row.marked != "no":
            tree.scroll_to_line(tree.cursor_line, animate=False)
            self._queue((Path(row.key),), False)
            return
        start = tree.rows.index(row) + 1
        for other in (*tree.rows[start:], *tree.rows[:start]):
            if other.marked != "no":
                tree.light(other.key)
                break

    def action_review(self) -> None:
        self.files.browser.post_message(self.AfterMarks(leave=False))

    def action_leave(self) -> None:
        self.files.browser.post_message(self.AfterMarks(leave=True))

    @on(AfterMarks)
    def after_marks(self, event: AfterMarks) -> None:
        if event.leave:
            self.leaving = True
            if not self.edits:
                self.dismiss()
        elif self.review.ask():
            self._status()

    @on(FileTree.Marked)
    def toggle(self, event: FileTree.Marked) -> None:
        path = Path(event.row.key)
        if can_be_marked(event.row):
            self._queue((path,), None)
        else:
            self.tell(f"{path.name} can't be backed up: {event.row.reason}")

    def action_leave_out(self) -> None:
        self._queue(self.count.problem_paths, False)

    def action_add(self) -> None:
        def add(paths: tuple[Path, ...] | None) -> None:
            if paths:
                self._queue(paths, True)
                self.files.browse(paths[0])

        self.ask(Picker("Add to the backup", several=True, start=self.files.folder), add)

    def _queue(self, paths: tuple[Path, ...], include: bool | None) -> None:
        self.edits.append((paths, include))
        if len(self.edits) == 1:
            self._apply_edits()

    @work(group="marks")
    async def _apply_edits(self) -> None:
        """One writer, in key order. Preserve any other choices made during disk access."""
        while self.edits:
            request = self.tasks.backup.model_copy(deep=True)
            issue = await asyncio.to_thread(_edit_files, request, *self.edits[0])
            self.tasks.backup.input_paths = request.input_paths
            self.tasks.backup.input_dirs = request.input_dirs
            self.edits.popleft()
            if issue:
                self.tell(issue.message)
        if self.leaving:
            self.dismiss()
        else:
            self.show_task()

    def action_find(self) -> None:
        self.files.search.clear()
        self.files.view = "find"
        self.files.search.focus()

    def action_close_find(self) -> None:
        self.files.view = "folders"
        self.files.browser.focus()

    def action_biggest(self, show: bool = True) -> None:
        self.files.view = "biggest" if show else "folders"
        self.files.browser.focus()

    @on(PrintPreview.Step)
    def change_print(self, event: PrintPreview.Step) -> None:
        step_print_choice(self.tasks.backup, self.tasks.settings, event.field, event.step)
        self.show_task()

    @on(ValueRow.Changed)
    def change_key(self, event: ValueRow.Changed) -> None:
        issue = backup_choices.step_choice(
            self.tasks.backup, event.choice.key, event.step, self.tasks.settings
        )
        if issue:
            self.tell(issue.message)
        self.show_task()

    def action_own_passphrase(self, own: bool) -> None:
        def accept(value: str | None) -> None:
            if own and value is None:
                return
            issue = self.tasks.backup.set_own_passphrase(value)
            if issue:
                self.tell(issue.message)
            self.show_task()

        if own:
            self.ask(
                PassphraseDialog(
                    "Your own passphrase", "Ethernity can't show or reset it later. Write it down."
                ),
                accept,
            )
        else:
            accept(None)

    def action_change_folder(self) -> None:
        def save(paths: tuple[Path, ...] | None) -> None:
            if paths:
                self.tasks.backup.output_dir = paths[0]
                self.show_task()

        folder = self.tasks.backup.destination().parent
        self.ask(Picker("Save the backup in", takes="folders", chosen=folder), save)

    def action_more_options(self) -> None:
        request, settings = self.tasks.backup, self.tasks.settings

        def store_base(_key: str, paths: tuple[Path, ...]) -> None:
            request.set_base_dir(paths[0] if paths else None)

        self.ask(
            OptionsDialog(
                "More options",
                "most backups need none of these",
                rows=lambda: backup_choices.option_rows(request, settings),
                step=lambda key, step: backup_choices.step_choice(request, key, step, settings),
                ask=lambda _: Picker(
                    "Keep paths from",
                    takes="folders",
                    start=self.files.folder,
                    chosen=request.base_dir,
                    nothing="Automatic",
                ),
                store=store_base,
            )
        )

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act == "larger_codes":
            self.action_more_options()
        elif act == "choose_folder":
            self.action_change_folder()
        super().go_on_after(ending, act)


def backup_job(state: BackupRequest, count: BackupCount, folder: Path) -> RunJob:
    """Freeze the answers at the handoff to review, even if counting is still in progress."""
    request = state.model_copy(deep=True)
    story = BackupStories.of(request, count)
    return RunJob(
        task="backup",
        state=request,
        stories=story,
        plan=story.plan,
        folder=folder,
        draw=backup_drawing(request),
        secrets=(request.passphrase,),
        needed=story.recovery.required if story.recovery else 0,
    )
