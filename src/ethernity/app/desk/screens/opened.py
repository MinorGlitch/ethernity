"""One opened backup, and the four tasks that work on it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Literal, TypeVar

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import ContentSwitcher, OptionList, Tab

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.fingerprint_words import FingerprintMatch
from ethernity.app.desk.home import TASK_NAMES
from ethernity.app.desk.opening.backup_files import (
    PagesToAdd,
    check_pages,
    describe_backup_files,
    source_from_files,
)
from ethernity.app.desk.opening.backup_reader import read_backup
from ethernity.app.desk.opening.backup_snapshot import (
    KEYS,
    BackupReading,
    BackupSource,
    OpenBackupSnapshot,
    OpenProblem,
    OpenStep,
    OpenTask,
    Way,
)
from ethernity.app.desk.opening.open_backup import OpenBackup
from ethernity.app.desk.opening.papers import PapersFacts, Stage as PaperStage
from ethernity.app.desk.panels.add import AddPanel
from ethernity.app.desk.panels.rebuild import RebuildPanel
from ethernity.app.desk.panels.replace import ReplacePanel
from ethernity.app.desk.panels.restore import RestorePanel
from ethernity.app.desk.panels.restore_facts import chosen_version
from ethernity.app.desk.panels.source import RefusedPanel, SourcePanel
from ethernity.app.desk.panels.task import OpenedPanel, list_backups
from ethernity.app.desk.panels.unlock import ProblemPanel, WrongPassphrase
from ethernity.app.desk.panels.versions import VersionList
from ethernity.app.desk.pictures.papers import PaperSketches, PapersPanel, SeenDesign, sketch_papers
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import DocTabs
from ethernity.app.desk.widgets.dialogs import DeskDialog, Masthead, PassphraseDialog, TaskScreen
from ethernity.app.desk.widgets.fingerprint import FingerprintDialog
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.parts import BarButton, ReviewBar, SavePlace
from ethernity.app.desk.widgets.paste import PasteDialog
from ethernity.app.desk.widgets.picker import FolderLine, Picker
from ethernity.app.desk.widgets.ways import WayList
from ethernity.core.execution_control import ExecutionControl

_Answer = TypeVar("_Answer")

# What is at the right of the slab "Backup": a task, or what stands in its way.
Stage = OpenTask | PaperStage | Literal["refused"]

# In the order of the tabs.
PANELS: Mapping[OpenTask, type[OpenedPanel]] = {
    "restore": RestorePanel,
    "add_files": AddPanel,
    "replace_recovery_docs": ReplacePanel,
    "rebuild": RebuildPanel,
}

_WIDE = 150
_LETTERS = "".join(dict.fromkeys(KEYS.values()))
_BUTTON_LETTERS = "rbx"

_ANOTHER = Way("open_another", "Open another backup")
_NOT_READ = OpenProblem(
    "BACKUP_NOT_READ",
    "This backup can't be opened",
    "Something went wrong while its pages were read.",
    (Way("choose_another", "Choose something else"),),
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
    counts it twice.
    """

    CSS_PATH = [
        "../styles/open_desk.tcss",
        "../styles/restore_panel.tcss",
        "../styles/add_panel.tcss",
        "../styles/replace_panel.tcss",
        "../styles/rebuild_panel.tcss",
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
        *(Binding(letter, f"take_way('{letter}')", letter, show=False) for letter in _LETTERS),
        *(Binding(letter, f"press('{letter}')", letter, show=False) for letter in _BUTTON_LETTERS),
        # The panels name this key, each in its own words, so it has none here.
        Binding("a", "add", show=False),
        Binding("w", "change_folder", "change folder"),
        Binding("c", "changes(True)", "changes"),
        Binding("c", "changes(False)", "all files"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "leave", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
    ]

    tab: reactive[OpenTask] = reactive[OpenTask]("restore", init=False)
    here: reactive[str] = reactive("")
    folder: reactive[Path] = reactive(Path)
    problem: reactive[OpenProblem | None] = reactive(None)
    # The papers of the backup while it is read and unlocked, and how they look in the design.
    papers: reactive[PapersFacts] = reactive(PapersFacts())
    sketches: reactive[PaperSketches] = reactive(PaperSketches())
    # The panel in place of a task. The papers stay the same panel until the backup is unlocked.
    panel: reactive[str] = reactive("papers")
    reasons: reactive[Mapping[str, str]] = reactive[Mapping[str, str]](dict)
    reason: reactive[str] = reactive("")
    stage: reactive[Stage] = reactive[Stage]("nothing")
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
        tasks: TaskModels,
        opened: OpenBackup,
        task: OpenTask,
        *,
        seen: SeenDesign | None = None,
    ) -> None:
        super().__init__(tasks)
        self.opened = opened
        # The number of the backup that the pages are for which are being looked at.
        self._pages_for: int | None = None
        self._panels = {key: panel(id=key) for key, panel in PANELS.items()}
        self._being_read: BackupReading | None = None
        self._leaving = False
        self.visit = 0
        self.source_panel = SourcePanel()
        self.place = SavePlace()
        self.bar = ReviewBar(Horizontal(self.place, classes="place"))
        for panel in self._panels.values():
            panel.desk = self
        self.set_reactive(OpenDesk.tab, task)
        self.set_reactive(OpenDesk.here, TASK_NAMES[task])
        if seen is not None and (seen.design, seen.paper_size) == self._design:
            # From the first frame on. Read later, the picture would come after the words.
            self.set_reactive(OpenDesk.sketches, seen.sketches)

    def compose(self) -> ComposeResult:
        with Horizontal(classes="head"):
            yield Masthead().data_bind(OpenDesk.here)
            tabs = (
                TaskTab(TASK_NAMES[task], id=task).data_bind(OpenDesk.reasons)
                for task in self._panels
            )
            yield DocTabs(*tabs, active=self.tab).data_bind(active=OpenDesk.tab)
        yield FolderLine(classes="where").data_bind(OpenDesk.folder)
        with Horizontal(classes="panels"):
            yield self.source_panel.data_bind(ways=OpenDesk.answers)
            with ContentSwitcher(initial=self.panel).data_bind(current=OpenDesk.panel):
                yield PapersPanel(id="papers").data_bind(
                    OpenDesk.ways, OpenDesk.sketches, facts=OpenDesk.papers
                )
                yield ProblemPanel().data_bind(OpenDesk.ways, OpenDesk.problem)
                yield RefusedPanel(id="refused").data_bind(OpenDesk.ways, OpenDesk.reason)
                yield from self._panels.values()
        self.place.data_bind(shown_folder=OpenDesk.folder)
        yield self.bar
        yield KeyRow()

    # What is on screen

    def on_mount(self) -> None:
        if self.sketches == PaperSketches():
            self.look_at_design(*self._design)

    @property
    def _design(self) -> tuple[str, str]:
        """The design of a new backup, and its paper size."""

        new_backup = self.tasks.backup
        return new_backup.design, new_backup.paper_size

    @work(group="design", exclusive=True, description="Read how the papers of a backup look")
    async def look_at_design(self, design: str, paper_size: str) -> None:
        self.sketches = await asyncio.to_thread(sketch_papers, design, paper_size)
        self.post_message(self.DesignSeen(SeenDesign(design, paper_size, self.sketches)))

    def on_screen_resume(self) -> None:
        # The app can have put other tasks in place meanwhile.
        self.visit += 1
        self.show_backup(resumed=True)

    def show_backup(self, *, resumed: bool = False) -> None:
        """Work out everything again, and read the backup if it changed."""

        opened, task = self.opened, self.tab
        states = self.tasks
        opened.activate(task, states.for_open_backup(task))
        snapshot, asks = opened.snapshot, opened.asks_newest(task)
        version = None
        if task == "restore" and snapshot is not None:
            version = chosen_version(states.restore, snapshot)
        backup_id = snapshot.backup_id if snapshot is not None else None
        self.here = f"backup {backup_id[:8]}" if backup_id else TASK_NAMES[task]
        self.folder = _folder_around(opened.source)
        self.problem = snapshot.problem if snapshot is not None else None
        self.reasons = {key: opened.why_not(key) or "" for key in self._panels}
        stage = self._stage_of(snapshot)
        self.answers = self._answers(asks=asks)
        another_panel = self._show_papers(stage)
        self.source_panel.show_source(opened, task, version.index if version else None, asks)
        moved = another_panel or stage != self.stage
        self.stage = stage
        self._panel_in_front.activate(resumed=resumed)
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
            self._panel_in_front.show_bar()
            if another_panel:
                self._light()

    @property
    def _checking(self) -> bool:
        """Whether new pages for this backup are still being looked at, not for one before it."""

        return self._pages_for is not None and self._pages_for == self.opened.number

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
                Way(way.key, asked.button) if asked and way.key == "add_files" else way
                for way in self.problem.ways
            )
            return ways if any(way.letter == "o" for way in ways) else (*ways, _ANOTHER)
        if stage == "refused" and (refusal := self.opened.refusal(self.tab)) is not None:
            return (*refusal.ways, _ANOTHER)
        return ()

    def show_actions(
        self,
        ready: Readiness | None,
        button: BarButton,
        name: str,
        folder: Path | None,
        options: tuple[ChoiceRow, ...],
        refusal: str,
    ) -> None:
        """A problem opening the backup takes precedence over the active tab."""
        if self.stage == "problem" and self.problem is not None:
            first = self.ways[0]
            asked = self.papers.asked
            ready = Readiness(asked.words if asked else self.problem.words, "wrong", blocks=True)
            button = BarButton(first.words, first.letter, self._take_first_way)
            name, folder, options, refusal = "", None, (), ""
        elif self.reason:
            ready = Readiness(self.reason, "asks", blocks=True)
            button = BarButton(button.label)
            options, refusal = (), ""

        self.bar.destination(name, options)
        self.place.place, self.place.refusal = folder, refusal
        self.bar.show_readiness(ready, refusal)
        self.bar.button.choice = button
        self.bar.set_class(not name, "-no-folder")
        self.bar.set_class(not button.label, "-no-button")
        if self.stage == "problem":
            self.bar.add_class("-way-out")
        self.refresh_bindings()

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
            self.tab = next((task for task in self._panels if task == event.tab.id), self.tab)

    def action_show_task(self, task: OpenTask) -> None:
        self.tab = task

    @on(OpenedPanel.TaskAsked)
    def open_asked_task(self, message: OpenedPanel.TaskAsked) -> None:
        message.stop()
        self.tab = message.task

    def watch_tab(self, previous: OpenTask, current: OpenTask) -> None:
        self._panels[previous].cancel_review()
        self.show_backup()

    # Going home

    def action_leave(self) -> None:
        self._leaving = True
        self._leave_if_asked()

    @on(OpenedPanel.ChangesStored)
    def leave_after_change(self, message: OpenedPanel.ChangesStored) -> None:
        message.stop()
        self._leave_if_asked()

    def _leave_if_asked(self) -> None:
        """Go Home once every change is stored. Closing would stop those that are on their way."""

        if self._leaving and not any(panel.is_changing for panel in self._panels.values()):
            self.dismiss()

    # Reading the backup

    def _read_if_needed(self) -> None:
        # Going from tab to tab changes nothing about a reading that has begun.
        if not self.opened.needs_reading:
            self._being_read = None
        elif not self.opened.matches(self._being_read):
            self._being_read = self.opened.reading()
            self.read_pages(self._being_read, self.opened.number)

    @work(group="reading", exclusive=True, description="Read the opened backup")
    async def read_pages(self, reading: BackupReading, number: int | None) -> None:
        # Another reading ends first, also one of a screen that was closed.
        async with self.opened.turn:
            snapshot = OpenBackupSnapshot(
                phase="failed", form=reading.source.form, problem=_NOT_READ
            )
            told = replace(reading, tell=partial(self._tell, number))
            with Attempt():
                snapshot = await ExecutionControl().run_in_thread(partial(read_backup, told))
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
        if self.problem is not None and self.problem.code == "PASSPHRASE_DID_NOT_OPEN":
            self._ask_for_passphrase()

    def _tell(self, number: int | None, step: OpenStep) -> None:
        """Called from the worker's thread with each step of what it reads."""

        self.post_message(OpenDesk.Told(number, step))

    @on(OpenedPanel.BackupChanged)
    def take_change(self, message: OpenedPanel.BackupChanged) -> None:
        message.stop()
        self.show_backup()

    def _replace_backup(self, source: BackupSource | None) -> None:
        """Open another backup, or none. Restore forgets the version that was chosen in this one."""

        if source is None:
            self.opened.close()
        else:
            self.opened.load(source)
        self.show_backup()

    # What the user can do

    @on(OptionList.OptionSelected, "WayList")
    def take_chosen_way(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        # The press before this one can have changed what is offered.
        way = next((way for way in self._offered if way.key == event.option.id), None)
        if way is not None:
            self._take_way(way)

    def action_press(self, letter: str) -> None:
        button = self.bar.button.choice
        if letter and letter == button.letter and button.run is not None:
            button.run()

    def _take_first_way(self) -> None:
        self.action_take_way(self.bar.button.choice.letter)

    def action_take_way(self, letter: str) -> None:
        way = next((way for way in self._offered if way.letter == letter), None)
        self._take_way(way or _ANOTHER)

    def action_change_folder(self) -> None:
        self._panel_in_front.change_folder()

    def _changes_panel(self, only: bool) -> RestorePanel | None:
        panel = self._panel_in_front
        if self.stage != "restore" or not isinstance(panel, RestorePanel):
            return None
        return panel if panel.offers_changes(only=only) else None

    def action_changes(self, only: bool) -> None:
        if (panel := self._changes_panel(only)) is not None:
            panel.show_changes(only=only)

    def _add_action(self) -> Callable[[], None] | None:
        """The backup has first use of A, then the panel that is on screen."""

        if self.stage != self.tab or any(way.letter == "a" for way in self._offered):
            return None
        panel = self._panel_in_front
        if isinstance(panel, AddPanel):
            return panel.action_add
        if isinstance(panel, RebuildPanel) and panel.bare:
            return panel.action_load_old_sheet
        return None

    def action_add(self) -> None:
        if (add := self._add_action()) is not None:
            add()

    def action_more_options(self) -> None:
        self._panel_in_front.more_options()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "take_way" and parameters != ("o",):
            offered = parameters[0] in {way.letter for way in self._offered}
        elif action == "press":
            offered = parameters == (self.bar.button.choice.letter,)
        elif action == "change_folder":
            offered = self.place.place is not None
        elif action == "changes":
            offered = self._changes_panel(only=parameters == (True,)) is not None
        elif action == "more_options":
            # A locked or sealed backup has options too.
            offered = self.opened.source is not None
        elif action == "add":
            offered = self._add_action() is not None
        else:
            offered = True
        return offered and super().check_action(action, parameters)

    @property
    def _offered(self) -> tuple[Way, ...]:
        return (*self.ways, *self.answers)

    @property
    def _panel_in_front(self) -> OpenedPanel:
        return self._panels[self.tab]

    def _take_way(self, way: Way) -> None:
        if not self.is_active:
            return
        match way.key:
            case "open_files" | "open_another" | "choose_another":
                self._ask(self._picker("Open a backup"), self.look_at_files)
            case "type_text":
                self._ask_for_text()
            case "add_sheets" | "add_signing_sheets":
                self._ask_for_sheets(signing_key=way.key == "add_signing_sheets")
            case "add_signing_pages" | "add_files" | "load_newer":
                questions = {
                    "add_signing_pages": way.words,
                    "add_files": "Load more pages",
                    "load_newer": "Load the newer update",
                }
                self._ask_for_pages(questions[way.key])
            case "type_passphrase" | "change_passphrase":
                self._ask_for_passphrase()
            case "allow_unsigned":
                self.opened.allow_unsigned_pages(True)
                self.show_backup()
            case "newest_last" | "change_answer":
                answer = (
                    self.opened.say_newest_is_last
                    if way.key == "newest_last"
                    else self.opened.forget_answer
                )
                answer()
                self._answered()
            case "check_fingerprint":
                self._ask_for_fingerprint()

    def _answered(self) -> None:
        self.show_backup()
        self._light()

    # The dialogs. A second key can arrive before the first one has opened its own.

    def _ask(self, dialog: DeskDialog[_Answer], take: Callable[[_Answer], object]) -> None:
        def answered(answer: _Answer | None) -> None:
            if answer is not None:
                take(answer)

        self.ask(dialog, answered)

    def _picker(
        self,
        question: str,
        *,
        takes: Literal["files", "either"] = "either",
        adding_to: tuple[Path, ...] | None = None,
    ) -> Picker:
        return Picker(
            question,
            takes=takes,
            several=True,
            start=self.folder,
            read_folder=partial(list_backups, adding_to=adding_to),
            describe=describe_backup_files,
        )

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
        self._ask(self._picker(question, adding_to=source.paths), self.look_at_new_pages)

    @work(group="choosing", exclusive=True, description="Look at the new pages")
    async def look_at_new_pages(self, paths: tuple[Path, ...]) -> None:
        """Add what can be read. One bad file would close the whole backup."""

        self._pages_for = number = self.opened.number
        self.show_backup()
        pages = PagesToAdd((), "Something went wrong. Nothing is added.")
        look = self.opened.keeping_scans(partial(check_pages, paths))
        with Attempt():
            pages = await ExecutionControl().run_in_thread(look)
        self._pages_for = None
        is_the_same = self.opened.number == number
        if is_the_same and pages.usable:
            self.opened.add_pages(pages.usable)
        self.show_backup()
        if is_the_same and pages.words is not None:
            self.tell(pages.words)

    @on(OpenedPanel.SheetsAsked)
    def ask_for_recovery_sheets(self, message: OpenedPanel.SheetsAsked) -> None:
        message.stop()
        self._ask_for_sheets(signing_key=False)

    def _ask_for_sheets(self, *, signing_key: bool) -> None:
        question = "Load signing-key shards" if signing_key else "Load shards"
        self._ask(
            self._picker(question, takes="files"),
            partial(self._add_sheets, signing_key=signing_key),
        )

    def _add_sheets(self, paths: tuple[Path, ...], *, signing_key: bool) -> None:
        self.opened.load_sheets(paths, signing_key=signing_key)
        self.show_backup()

    def _ask_for_passphrase(self) -> None:
        if self.problem is not None and self.opened.passphrase is not None:
            self._ask(WrongPassphrase(self.problem, self.opened.passphrase), self._use_passphrase)
            return
        question = "Type the passphrase"
        reason = "It is what you wrote down when you made the backup, or its recovery guide has it."
        self._ask(PassphraseDialog(question, reason, twice=False), self._use_passphrase)

    def _use_passphrase(self, passphrase: str) -> None:
        self.opened.use_passphrase(passphrase)
        self.show_backup()

    def _ask_for_fingerprint(self) -> None:
        snapshot = self.opened.snapshot
        if snapshot is not None and snapshot.newest is not None:
            dialog = FingerprintDialog(snapshot.newest.name, snapshot.versions)
            self._ask(dialog, self._take_fingerprint)

    def _take_fingerprint(self, match: FingerprintMatch) -> None:
        if self.opened.newest_matches(match):
            self._answered()
        else:
            self._ask_for_pages("Load the newer update")

    @on(VersionList.Lit)
    def take_version(self, message: VersionList.Lit) -> None:
        message.stop()
        if message.is_late or self.opened.snapshot is None:
            return
        if refusal := self.opened.choose_version(message.index):
            self.tell(refusal)
        self.show_backup()

    # Runs

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act is None:
            if ending.task_is_over:
                self._replace_backup(None)
            super().go_on_after(ending, act)
            return
        self.show_backup()
        self._panel_in_front.go_on_after(ending, act)


def _folder_around(source: BackupSource | None) -> Path:
    if source is None or not source.paths:
        return Path.cwd()
    return source.paths[0].parent


__all__ = ["PANELS", "OpenDesk", "OpenTask", "TaskTab"]
