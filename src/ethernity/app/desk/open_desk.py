"""One opened backup, and the four tasks that work on it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Literal, TypeVar

from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, ContentSwitcher, Footer, OptionList, Tab

from ethernity.app.desk.add_panel import AddPanel
from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import DocTabs
from ethernity.app.desk.dialogs import DeskDialog, Masthead, PassphraseDialog, TaskScreen
from ethernity.app.desk.fingerprint import FingerprintDialog
from ethernity.app.desk.home import TASK_NAMES
from ethernity.app.desk.papers import PaperSketches, PapersPanel, SeenDesign, sketch_papers
from ethernity.app.desk.paste import PasteDialog
from ethernity.app.desk.picker import FolderLine, Picker
from ethernity.app.desk.rebuild_panel import RebuildPanel
from ethernity.app.desk.replace_panel import ReplacePanel
from ethernity.app.desk.restore_panel import RestorePanel
from ethernity.app.desk.source_panel import RefusedPanel, SourcePanel
from ethernity.app.desk.task_panel import BarFacts, DeskFacts, TaskBar, TaskPanel, list_backups
from ethernity.app.desk.unlock_panel import ProblemPanel, WrongPassphrase
from ethernity.app.desk.versions_panel import VersionList
from ethernity.app.desk.ways import KEYS, Way, WayKey, WayList
from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_files import (
    PagesToAdd,
    check_pages,
    describe_backup_files,
    mark_backup_files,
    source_from_files,
)
from ethernity.tasks.backup_reader import read_backup
from ethernity.tasks.backup_snapshot import (
    BackupReading,
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    OpenTask,
    WayOn,
)
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.file_scan import FolderListing, list_folder
from ethernity.tasks.fingerprint import FingerprintMatch
from ethernity.tasks.open_backup import OpenBackup
from ethernity.tasks.papers import PapersFacts
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.restore import (
    RestoreTaskState,
    choose_version,
    chosen_version,
    follow_opened_backup,
)
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.source_assessment import RecoveryTaskState
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_State = TypeVar("_State", bound=TaskState)
_Answer = TypeVar("_Answer")

# In the order of the tabs.
OPEN_TASKS: tuple[OpenTask, ...] = ("restore", "add_files", "replace_recovery_docs", "rebuild")

# What is at the right of the slab "Backup": a task, or what stands in its way.
Stage = Literal[
    "nothing",
    "reading",
    "problem",
    "locked",
    "refused",
    "restore",
    "add_files",
    "replace_recovery_docs",
    "rebuild",
]

# What each task shows.
PANELS: Mapping[OpenTask, type[TaskPanel]] = {
    "restore": RestorePanel,
    "add_files": AddPanel,
    "replace_recovery_docs": ReplacePanel,
    "rebuild": RebuildPanel,
}

# From this width on, the line of keys has room for all keys of every panel.
_WIDE = 150
_LETTERS = "".join(dict.fromkeys(KEYS.values()))
_BUTTON_LETTERS = "rbx"
_CHOOSE = Binding.Group("do what stands beside that letter", compact=True)
_GO_ON = Binding.Group("the button with that letter", compact=True)

_ANOTHER = Way("open_another", "Open another backup")
_NOT_READ = OpenProblem(
    "BACKUP_NOT_READ",
    "This backup can't be opened",
    "Something went wrong while its pages were read.",
    (WayOn("choose_another", "Choose something else"),),
)


class TaskTab(Tab):
    """A tab that is dim while its task can't be used. It says why, and can still be opened."""

    reasons: reactive[Mapping[str, str]] = reactive[Mapping[str, str]](dict)

    def watch_reasons(self, reasons: Mapping[str, str]) -> None:
        reason = reasons.get(self.id or "", "")
        self.set_class(bool(reason), "-off")
        self.tooltip = Content(shown_text(reason)) if reason else None


class OpenDesk(TaskScreen):
    """An opened backup. ``tab`` is the task on top. The app gives the one to start on.

    ``show_backup`` works out everything on screen again: after each change, and when the screen
    comes back to the top. Only the task in front has the backup in its state, so that nothing
    counts it twice. ``read`` is what a worker calls to read the backup, and ``check`` what it calls
    to look at more pages first.
    """

    CSS_PATH = [
        "open_desk.tcss",
        "restore_panel.tcss",
        "add_panel.tcss",
        "replace_panel.tcss",
        "rebuild_panel.tcss",
    ]
    # The screen gives the focus itself. Textual would also give it to a list that isn't shown.
    AUTO_FOCUS = ""
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (120, "-usual"), (_WIDE, "-wide")]
    BINDINGS = [
        Binding("1", "show_task('restore')", "task", key_display="1-4"),
        Binding("2", "show_task('add_files')", "Add files", show=False),
        Binding("3", "show_task('replace_recovery_docs')", "Replace shards", show=False),
        Binding("4", "show_task('rebuild')", "Rebuild", show=False),
        Binding("tab", "app.focus_next", "next"),
        *(
            Binding(letter, f"take_way('{letter}')", letter, show=False, group=_CHOOSE)
            for letter in _LETTERS
        ),
        *(
            Binding(letter, f"press('{letter}')", letter, show=False, group=_GO_ON)
            for letter in _BUTTON_LETTERS
        ),
        # The panels name this key, each in its own words, so it has none here.
        Binding("a", "add", show=False),
        Binding("w", "change_folder('told')", "change folder"),
        # The same key where the line of keys has no room to tell it.
        Binding("w", "change_folder", "change folder", show=False),
        Binding("c", "changes(True)", "changes"),
        Binding("c", "changes(False)", "all files"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "leave", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
    ]

    tab: reactive[OpenTask] = reactive[OpenTask]("restore", init=False)
    wide: reactive[bool] = reactive(False, bindings=True)
    here: reactive[str] = reactive("")
    folder: reactive[Path] = reactive(Path)
    facts: reactive[DeskFacts | None] = reactive(None)
    snapshot: reactive[OpenBackupSnapshot | None] = reactive(None)
    problem: reactive[OpenProblem | None] = reactive(None)
    # The papers of the backup while it is read and unlocked, and how they look in the design.
    papers: reactive[PapersFacts] = reactive(PapersFacts())
    sketches: reactive[PaperSketches] = reactive(PaperSketches())
    # The panel in place of a task. The papers stay the same panel until the backup is unlocked.
    panel: reactive[str] = reactive("papers")
    reasons: reactive[Mapping[str, str]] = reactive[Mapping[str, str]](dict)
    reason: reactive[str] = reactive("")
    stage: reactive[Stage] = reactive[Stage]("nothing")
    bar: reactive[BarFacts] = reactive(BarFacts(), bindings=True)
    # What the user can do about the backup, beside the versions and in place of a task.
    answers: reactive[tuple[Way, ...]] = reactive((), bindings=True)
    ways: reactive[tuple[Way, ...]] = reactive((), bindings=True)

    class Told(Message):
        """The worker that reads the backup with this number has read on."""

        def __init__(self, number: int | None, step: OpenStep) -> None:
            super().__init__()
            self.number = number
            self.step = step

    class ReadingEnded(Message):
        """The worker is done. It comes after all steps, as they wait in the same queue."""

        def __init__(self, reading: BackupReading, snapshot: OpenBackupSnapshot) -> None:
            super().__init__()
            self.reading = reading
            self.snapshot = snapshot

    class DesignSeen(Message):
        """It is known how the papers look. For the app, which gives it to the next screen."""

        def __init__(self, seen: SeenDesign) -> None:
            super().__init__()
            self.seen = seen

    def __init__(
        self,
        read_states: Callable[[], Mapping[TaskKey, TaskState]],
        opened: OpenBackup,
        task: OpenTask,
        *,
        seen: SeenDesign | None = None,
        sketch: Callable[[str, str], PaperSketches] = sketch_papers,
        read: Callable[[BackupReading], OpenBackupSnapshot] = read_backup,
        check: Callable[[Sequence[Path]], PagesToAdd] = check_pages,
        read_folder: Callable[[Path], FolderListing] = list_folder,
        panels: Mapping[OpenTask, Callable[..., TaskPanel]] = PANELS,
    ) -> None:
        super().__init__(read_states)
        self.opened = opened
        self._sketch = sketch
        self._read = read
        self._check = check
        # The number of the backup that the pages are for which are being looked at.
        self._pages_for: int | None = None
        self._read_folder = read_folder
        self._panels = {key: panel(id=key) for key, panel in panels.items()}
        self._bars: dict[str, BarFacts] = {}
        self._being_read: BackupReading | None = None
        self._asked_run: TaskKey | None = None
        self._leaving = False
        self._visit = 0
        self.set_reactive(OpenDesk.tab, task)
        self.set_reactive(OpenDesk.here, TASK_NAMES[task])
        if seen is not None and (seen.design, seen.paper_size) == self._design:
            # From the first frame on. Read later, the picture would come after the words.
            self.set_reactive(OpenDesk.sketches, seen.sketches)

    @property
    def just_typed(self) -> str:
        return " and ".join(panel.just_typed for panel in self._panels.values() if panel.just_typed)

    def compose(self) -> ComposeResult:
        with Horizontal(classes="head"):
            yield Masthead().data_bind(OpenDesk.here)
            tabs = (
                TaskTab(TASK_NAMES[task], id=task).data_bind(OpenDesk.reasons)
                for task in OPEN_TASKS
            )
            yield DocTabs(*tabs, active=self.tab).data_bind(active=OpenDesk.tab)
        yield FolderLine(classes="where").data_bind(OpenDesk.folder)
        with Horizontal(classes="panels"):
            yield SourcePanel().data_bind(OpenDesk.facts, ways=OpenDesk.answers)
            with ContentSwitcher(initial=self.panel).data_bind(current=OpenDesk.panel):
                yield PapersPanel(id="papers").data_bind(
                    OpenDesk.ways, OpenDesk.sketches, facts=OpenDesk.papers
                )
                yield ProblemPanel(id="problem").data_bind(OpenDesk.ways, OpenDesk.problem)
                yield RefusedPanel(id="refused").data_bind(OpenDesk.ways, OpenDesk.reason)
                for panel in self._panels.values():
                    yield panel.data_bind(OpenDesk.facts)
        yield TaskBar(classes="bar").data_bind(OpenDesk.folder, facts=OpenDesk.bar)
        yield Footer(show_command_palette=False)

    # What is on screen

    @on(events.Resize)
    def see_what_fits(self, event: events.Resize) -> None:
        self.wide = event.size.width >= _WIDE

    def on_mount(self) -> None:
        if self.sketches == PaperSketches():
            self.look_at_design(*self._design)

    @property
    def _design(self) -> tuple[str, str]:
        """The design of a new backup, and its paper size."""

        new_backup = self._state("backup", BackupTaskState)
        return new_backup.design, new_backup.paper_size

    @work(group="design", exclusive=True, description="Read how the papers of a backup look")
    async def look_at_design(self, design: str, paper_size: str) -> None:
        self.sketches = await asyncio.to_thread(self._sketch, design, paper_size)
        self.post_message(self.DesignSeen(SeenDesign(design, paper_size, self.sketches)))

    def on_screen_resume(self) -> None:
        # The app can have put other tasks in place meanwhile.
        self._visit += 1
        self.show_backup()

    def show_backup(self) -> None:
        """Work out everything again, and read the backup if it changed."""

        opened, task = self.opened, self.tab
        self._fill_the_task_in_front()
        snapshot, asks = opened.snapshot, opened.asks_newest(task)
        version = None
        if snapshot is not None:
            version = chosen_version(self._state("restore", RestoreTaskState), snapshot)
        backup_id = snapshot.backup_id if snapshot is not None else None
        self.here = f"backup {backup_id[:8]}" if backup_id else TASK_NAMES[task]
        self.folder = _folder_around(opened.source)
        self.snapshot = snapshot
        self.problem = snapshot.problem if snapshot is not None else None
        self.reasons = {key: opened.why_not(key) or "" for key in OPEN_TASKS}
        stage = self._stage_of(snapshot)
        self.answers = self._answers(asks=asks)
        another_panel = self._show_papers(stage)
        self.facts = DeskFacts(
            task=task,
            opened=opened,
            read_states=self.read_states,
            phase=opened.phase,
            source=opened.source,
            snapshot=snapshot,
            version=version.index if version is not None else None,
            answer=opened.newest_answer,
            asks_newest=asks,
            here=self.here,
            folder=self.folder,
            visit=self._visit,
        )
        moved, self.stage = another_panel or stage != self.stage, stage
        self._show_bar()
        if moved or self.focused is None:
            self._light()
        self._read_if_needed()

    def _show_papers(self, stage: Stage) -> bool:
        """Work out the papers, and what follows from them: the panel, the ways, the words.

        True when another panel is in front now. Then what had the focus can be hidden.
        """

        panel_before = self.panel
        papers = PapersFacts()
        if stage in ("nothing", "reading", "locked", "problem"):
            papers = self.opened.papers(stage, looks_at_pages=self._checking)
        self.papers = papers
        in_papers = stage in ("nothing", "reading", "locked") or papers.asked is not None
        self.panel = "papers" if in_papers else stage
        self.reason = papers.doing or self.reasons[self.tab]
        self.ways = self._ways_at(stage)
        return self.panel != panel_before

    @on(Told)
    def take_step(self, message: Told) -> None:
        """Show what was read. A step for a backup that is no longer open is for nobody."""

        message.stop()
        if message.number == self.opened.number:
            self.opened.note(message.step)
            another_panel = self._show_papers(self.stage)
            self._show_bar()
            if another_panel:
                self._light()

    @property
    def _checking(self) -> bool:
        """Whether new pages for this backup are still being looked at, not for one before it."""

        return self._pages_for is not None and self._pages_for == self.opened.number

    def _state(self, task: TaskKey, kind: type[_State]) -> _State:
        return require_state(self.read_states()[task], kind)

    def _fill_the_task_in_front(self) -> None:
        if self.opened.source is None:
            return
        states, nothing = self.read_states(), OpenBackup()
        for task in OPEN_TASKS:
            state = require_state(states[task], RecoveryTaskState)
            if task != self.tab:
                nothing.fill(task, state)
            elif isinstance(state, RestoreTaskState):
                follow_opened_backup(state, self.opened)
            else:
                self.opened.fill(task, state)

    def _stage_of(self, snapshot: OpenBackupSnapshot | None) -> Stage:
        if snapshot is None or self._checking:
            return "nothing" if self.opened.source is None else "reading"
        if snapshot.problem is not None:
            return "problem"
        if snapshot.phase != "open":
            return "locked"
        return self.tab if snapshot.why_not(self.tab) is None else "refused"

    def _answers(self, *, asks: bool) -> tuple[Way, ...]:
        snapshot, task = self.opened.snapshot, self.tab
        if snapshot is None or self._checking or snapshot.why_not(task) is not None:
            return ()
        question = snapshot.newest_question(task) if asks else None
        if question is not None:
            return (
                Way("newest_last", question.said_last),
                Way("load_newer", "Yes, load it"),
                Way("check_fingerprint", "Not sure, help me check"),
            )
        if snapshot.needs_newest(task) and self.opened.answer_words:
            return (Way("change_answer", "Change the answer"),)
        return ()

    def _ways_at(self, stage: Stage) -> tuple[Way, ...]:
        """What the user can do in place of a task. A task brings its own."""

        if stage == "nothing":
            return (
                Way("open_files", "Open a folder, scans or PDFs"),
                Way("type_text", "Type the text of the recovery guide"),
            )
        if stage == "reading":
            return (_ANOTHER,)
        if stage == "locked":
            return (
                Way("add_sheets", "Load shards"),
                Way("type_passphrase", "Type the passphrase"),
                _ANOTHER,
            )
        if stage == "problem" and self.problem is not None:
            asked = self.papers.asked
            ways = tuple(
                Way(way.key, asked.button if asked and way.key == "add_files" else way.label)
                for way in self.problem.ways
            )
            return ways if any(way.letter == "o" for way in ways) else (*ways, _ANOTHER)
        if stage == "refused" and (refusal := self.opened.refusal(self.tab)) is not None:
            return (*(Way(way.key, way.label) for way in refusal.ways), _ANOTHER)
        return ()

    def _show_bar(self) -> None:
        bar = self._bars.get(self.tab, BarFacts())
        if self.stage == "problem" and self.problem is not None:
            first = self.ways[0]
            asked = self.papers.asked
            words = asked.words if asked is not None else self.problem.words
            self.bar = BarFacts(
                readiness=Readiness(words, "wrong", blocks=True),
                button=first.words,
                letter=first.letter,
                way_out=True,
            )
        elif self.reason:
            self.bar = BarFacts(
                readiness=Readiness(self.reason, "asks", blocks=True),
                button=bar.button,
                folder_name=bar.folder_name,
                place=bar.place,
            )
        else:
            self.bar = bar

    @on(TaskPanel.BarChanged)
    def take_bar(self, message: TaskPanel.BarChanged) -> None:
        message.stop()
        self._bars[message.task or ""] = message.bar
        self._show_bar()

    # The focus

    def _light(self) -> None:
        """Go to the question, if there is one, or to what is at the right."""

        self.set_focus(None)
        if len(self.answers) > 1 and self.focus_next("NewestPanel *") is not None:
            return
        if self.focus_next("ContentSwitcher *") is None:
            self.focus_next()

    @on(WayList.Shown)
    def light_new_ways(self, message: WayList.Shown) -> None:
        """While the screen opens, the lists get their lines after it. Then nothing is lit yet."""

        message.stop()
        if self.focused is None or (message.open_question and len(self.answers) > 1):
            self._light()

    # Going from one task to another

    @on(DocTabs.TabActivated)
    def follow_tab(self, event: DocTabs.TabActivated) -> None:
        # The tabs also report what ``tab`` told them. An old report would turn a newer choice back.
        if event.tab.id == event.tabs.active:
            self.tab = next((task for task in OPEN_TASKS if task == event.tab.id), self.tab)

    def action_show_task(self, task: OpenTask) -> None:
        self.tab = task

    @on(TaskPanel.TaskAsked)
    def open_asked_task(self, message: TaskPanel.TaskAsked) -> None:
        message.stop()
        self.tab = message.task

    def watch_tab(self) -> None:
        self.show_backup()

    # Going home

    def action_leave(self) -> None:
        self._leaving = True
        self._leave_if_asked()

    @on(TaskPanel.ChangesStored)
    def leave_after_change(self, message: TaskPanel.ChangesStored) -> None:
        message.stop()
        self._leave_if_asked()

    def _leave_if_asked(self) -> None:
        """Go Home once every change is stored. Closing would stop those that are on their way."""

        if self._leaving and not any(panel.is_changing for panel in self._panels.values()):
            self.dismiss()

    # Reading the backup

    def _read_if_needed(self) -> None:
        # Going from tab to tab changes nothing about a reading that has begun.
        if self.opened.needs_reading and self.opened.reading() != self._being_read:
            self._being_read = self.opened.reading()
            self.read_pages(self._being_read, self.opened.number)

    @work(group="reading", exclusive=True, description="Read the opened backup")
    async def read_pages(self, reading: BackupReading, number: int | None = None) -> None:
        # Another reading ends first, also one of a screen that was closed.
        async with self.opened.turn:
            snapshot = OpenBackupSnapshot(
                phase="failed", form=reading.source.form, problem=_NOT_READ
            )
            told = replace(reading, tell=partial(self._tell, number))
            with Attempt():
                snapshot = await ExecutionControl().run_in_thread(partial(self._read, told))
            with Attempt():
                await ExecutionControl().run_in_thread(self.opened.forget_lost_scans)
        self.post_message(OpenDesk.ReadingEnded(reading, snapshot))

    @on(ReadingEnded)
    def take_reading(self, message: ReadingEnded) -> None:
        """Take over what was found, unless another reading began since."""

        message.stop()
        if message.reading is not self._being_read:
            return
        self._being_read = None
        stored = self.opened.store(message.reading, message.snapshot)
        words = self.opened.end_trial() if stored else None
        self.show_backup()
        if words is not None:
            self.tell(words)
        self._ask_again_for_a_wrong_passphrase()

    def _tell(self, number: int | None, step: OpenStep) -> None:
        """Called from the worker's thread with each step of what it reads."""

        self.post_message(OpenDesk.Told(number, step))

    @on(TaskPanel.BackupChanged)
    def take_change(self, message: TaskPanel.BackupChanged) -> None:
        message.stop()
        self.show_backup()

    def _replace_backup(self, source: BackupSource | None) -> None:
        """Open another backup, or none. Restore forgets the version that was chosen in this one."""

        restore = self._state("restore", RestoreTaskState)
        self.opened.fill("restore", restore)
        if source is None:
            self.opened.close()
        else:
            self.opened.load(source)
        follow_opened_backup(restore, self.opened)
        self.show_backup()

    # What the user can do

    @on(OptionList.OptionSelected, "WayList")
    def take_chosen_way(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        # The press before this one can have changed what is offered.
        way = next((way for way in self._offered if way.key == event.option.id), None)
        if way is not None:
            self._take_way(way)

    @on(Button.Pressed, ".bar GoOnButton")
    def press_button(self, event: Button.Pressed) -> None:
        event.stop()
        self.action_press(self.bar.letter)

    def action_press(self, letter: str) -> None:
        if letter and letter == self.bar.letter:
            if self.bar.way_out and letter in _LETTERS:
                self.action_take_way(letter)
            else:
                self._panel_in_front.go_on()

    def action_take_way(self, letter: str) -> None:
        way = next((way for way in self._offered if way.letter == letter), None)
        self._take_way(way or _ANOTHER)

    def action_change_folder(self, _told: str = "") -> None:
        self._panel_in_front.change_folder()

    def action_changes(self, only: bool) -> None:
        self._panel_in_front.show_changes(only=only)

    def action_add(self) -> None:
        self._panel_in_front.add()

    def action_more_options(self) -> None:
        self._panel_in_front.more_options()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        panel = self._panel_in_front
        if action == "take_way" and parameters != ("o",):
            offered = parameters[0] in {way.letter for way in self._offered}
        elif action == "press":
            offered = parameters == (self.bar.letter,)
        elif action == "change_folder":
            offered = bool(self.bar.folder_name) and (not parameters or self._has_room_for_all_keys)
        elif action == "changes":
            offered = self._offers_changes(only=parameters == (True,))
        elif action == "more_options":
            offered = panel.offers_options
        elif action == "add":
            taken = "a" in {way.letter for way in self._offered}
            is_shown = self.stage == self.tab
            offered = is_shown and panel.offers_add and not taken
        else:
            offered = True
        return offered and super().check_action(action, parameters)

    def _offers_changes(self, *, only: bool) -> bool:
        return self.stage == self.tab and self._panel_in_front.offers_changes(only=only)

    @property
    def _has_room_for_all_keys(self) -> bool:
        """Whether the line of keys has room for the folder beside the key for the changes."""

        return self.wide or not any(self._offers_changes(only=only) for only in (True, False))

    @property
    def _offered(self) -> tuple[Way, ...]:
        return (*self.ways, *self.answers)

    @property
    def _panel_in_front(self) -> TaskPanel:
        return self._panels[self.tab]

    def _take_way(self, way: Way) -> None:
        if not self.is_active:
            return
        acts: dict[WayKey, Callable[[], None]] = {
            "open_files": self._ask_for_backup,
            "open_another": self._ask_for_backup,
            "choose_another": self._ask_for_backup,
            "type_text": self._ask_for_text,
            "add_sheets": partial(self._ask_for_sheets, signing_key=False),
            "add_signing_sheets": partial(self._ask_for_sheets, signing_key=True),
            "add_signing_pages": partial(self._ask_for_pages, way.words),
            "add_files": partial(self._ask_for_pages, "Load more pages"),
            "type_passphrase": self._ask_for_passphrase,
            "change_passphrase": self._ask_for_passphrase,
            "allow_unsigned": partial(
                self._change, partial(self.opened.allow_unsigned_pages, True)
            ),
            "newest_last": partial(self._answer, self.opened.say_newest_is_last),
            "load_newer": partial(self._ask_for_pages, "Load the newer update"),
            "check_fingerprint": self._ask_for_fingerprint,
            "change_answer": partial(self._answer, self.opened.forget_answer),
        }
        acts[way.key]()

    def _change(self, change: Callable[[], None]) -> None:
        change()
        self.show_backup()

    def _answer(self, answer: Callable[[], None]) -> None:
        self._change(answer)
        self._light()

    # The dialogs. A second key can arrive before the first one has opened its own.

    def _ask(self, dialog: DeskDialog[_Answer], take: Callable[[_Answer], None]) -> None:
        def answered(answer: _Answer | None) -> None:
            if answer is not None:
                take(answer)

        self.ask(dialog, answered)

    def _ask_for_backup(self) -> None:
        self._ask(
            Picker(
                "Open a backup",
                several=True,
                start=self.folder,
                read_folder=partial(list_backups, read_folder=self._read_folder),
                describe=describe_backup_files,
            ),
            self._open_files,
        )

    def _open_files(self, paths: tuple[Path, ...]) -> None:
        self.look_at_files(paths)

    @work(group="choosing", exclusive=True, description="Look at the chosen files")
    async def look_at_files(self, paths: tuple[Path, ...]) -> None:
        # Looks into a text file, which can be on a slow disk.
        source = await asyncio.to_thread(source_from_files, paths)
        self._replace_backup(source)

    def _ask_for_text(self) -> None:
        source = self.opened.source
        before = source.text if source is not None else None
        self._ask(PasteDialog(before or ""), self._open_text)

    def _open_text(self, text: str) -> None:
        self._replace_backup(BackupSource("text", text=text))

    def _ask_for_pages(self, question: str) -> None:
        source = self.opened.source
        if source is None or not source.takes_files:
            self.tell("This backup came as text. Open all its pages together, as files.")
            return
        self._ask(
            Picker(
                question,
                several=True,
                start=self.folder,
                read_folder=partial(_list_pages, self._read_folder, source.paths),
                describe=describe_backup_files,
            ),
            self._add_pages,
        )

    def _add_pages(self, paths: tuple[Path, ...]) -> None:
        self.look_at_new_pages(paths)

    @work(group="choosing", exclusive=True, description="Look at the new pages")
    async def look_at_new_pages(self, paths: tuple[Path, ...]) -> None:
        """Add what can be read. One bad file would close the whole backup."""

        self._pages_for = number = self.opened.number
        self.show_backup()
        pages = PagesToAdd((), "Something went wrong. Nothing is added.")
        look = self.opened.keeping_scans(partial(self._check, paths))
        with Attempt():
            pages = await ExecutionControl().run_in_thread(look)
        self._pages_for = None
        is_the_same = self.opened.number == number
        if is_the_same and pages.usable:
            self.opened.add_pages(pages.usable)
        self.show_backup()
        if is_the_same and pages.words is not None:
            self.tell(pages.words)

    @on(TaskPanel.SheetsAsked)
    def ask_for_asked_sheets(self, message: TaskPanel.SheetsAsked) -> None:
        message.stop()
        self._ask_for_sheets(signing_key=message.signing_key)

    def _ask_for_sheets(self, *, signing_key: bool) -> None:
        question = "Load signing-key shards" if signing_key else "Load shards"
        self._ask(
            Picker(
                question,
                takes="files",
                several=True,
                start=self.folder,
                read_folder=partial(list_backups, read_folder=self._read_folder),
                describe=describe_backup_files,
            ),
            partial(self._add_sheets, signing_key=signing_key),
        )

    def _add_sheets(self, paths: tuple[Path, ...], *, signing_key: bool) -> None:
        self._change(partial(self.opened.load_sheets, paths, signing_key=signing_key))

    def _ask_for_passphrase(self) -> None:
        if self.opened.has_passphrase and self.problem is not None:
            self._ask(self._wrong_passphrase(self.problem), self._use_passphrase)
            return
        question = "Type the passphrase"
        reason = "It is what you wrote down when you made the backup, or its recovery guide has it."
        self._ask(PassphraseDialog(question, reason, twice=False), self._use_passphrase)

    def _ask_again_for_a_wrong_passphrase(self) -> None:
        problem = self.problem
        if problem is not None and problem.code == "PASSPHRASE_DID_NOT_OPEN":
            self._ask(self._wrong_passphrase(problem), self._use_passphrase)

    def _wrong_passphrase(self, problem: OpenProblem) -> WrongPassphrase:
        typed = require_state(self.read_states()[self.tab], RecoveryTaskState).passphrase or ""
        return WrongPassphrase(problem, typed)

    def _use_passphrase(self, passphrase: str) -> None:
        self._change(partial(self.opened.use_passphrase, passphrase))

    def _ask_for_fingerprint(self) -> None:
        snapshot = self.opened.snapshot
        if snapshot is not None and snapshot.newest is not None:
            dialog = FingerprintDialog(snapshot.newest.name, snapshot.versions)
            self._ask(dialog, self._take_fingerprint)

    def _take_fingerprint(self, match: FingerprintMatch) -> None:
        if self.opened.newest_matches(match):
            self._answer(self.show_backup)
        else:
            self._ask_for_pages("Load the newer update")

    @on(VersionList.Lit)
    def take_version(self, message: VersionList.Lit) -> None:
        message.stop()
        if message.is_late or (snapshot := self.opened.snapshot) is None:
            return
        issue = choose_version(self._state("restore", RestoreTaskState), snapshot, message.index)
        if issue is not None:
            self.tell(issue.message)
        self.show_backup()

    # Runs

    @on(TaskScreen.RunAsked)
    def note_run(self, message: TaskScreen.RunAsked) -> None:
        """The app takes it from here. What comes back is for the task that asked."""

        self._asked_run = message.job.task

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act is None:
            if ending.task_is_over:
                self._replace_backup(None)
            super().go_on_after(ending, act)
            return
        task = next((task for task in OPEN_TASKS if task == self._asked_run), self.tab)
        self.tab = task
        self.show_backup()
        self._panel_in_front.go_on_after(ending, act)


def _list_pages(
    read_folder: Callable[[Path], FolderListing], loaded: tuple[Path, ...], folder: Path
) -> FolderListing:
    return mark_backup_files(read_folder(folder), loaded, only_scans=True)


def _folder_around(source: BackupSource | None) -> Path:
    if source is None or not source.paths:
        return Path.cwd()
    return source.paths[0].parent


__all__ = ["OPEN_TASKS", "PANELS", "OpenDesk", "OpenTask", "TaskTab"]
