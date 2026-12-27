"""What a task on an opened backup is built on: its panel, and the bar below all of them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, ClassVar, Literal, TypeVar

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import ListView
from textual.worker import Worker

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import DocumentItem, DocumentList
from ethernity.app.desk.dialogs import DeskDialog, OptionsDialog, TaskScreen
from ethernity.app.desk.parts import (
    READY_SIGNS,
    GoOnButton,
    NamedValue,
    PanelDocuments,
    SavePlace,
    Words,
    prints_slab,
)
from ethernity.app.desk.paste import PasteDialog
from ethernity.app.desk.pictures import Document, PageView
from ethernity.app.desk.run_screen import RunJob
from ethernity.core.execution_control import ExecutionControl, cancellation_point
from ethernity.tasks.backup_files import mark_backup_files, signatures_in, source_from_files
from ethernity.tasks.choices import ChoiceRow
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.file_scan import FolderListing, list_folder
from ethernity.tasks.models import DocumentKind, TaskIssue
from ethernity.tasks.open_backup import (
    BackupSource,
    NewestAnswer,
    OpenBackup,
    OpenBackupSnapshot,
    OpenTask,
    Phase,
)
from ethernity.tasks.page_plan import DocumentPages, DocumentRow
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_State = TypeVar("_State", bound=TaskState)
_Answer = TypeVar("_Answer")

# Whether the last look before a run can open: it can, it has to wait for something, or it can't.
Review = Literal["now", "later", "no"]

# The groups of the workers of a panel that end with a change of the task or of the opened backup.
_CHANGES = ("choose", "files", "option")


@dataclass(frozen=True, slots=True, kw_only=True)
class DeskFacts:
    """What OpenDesk knows about the opened backup. Any change of it is a new one.

    - ``task`` is the task in front. Only its state has the backup in it.
    - ``opened`` and ``read_states`` are live. Ask them each time and keep nothing of them.
    - ``source`` is what was opened: a folder, files or text.
    - ``snapshot`` is None while nothing is open, and while the backup is being read.
    - ``version`` is the version that Restore restores, by its index.
    - ``here`` are the words for ``RunJob.here``, and ``folder`` is the one for ``RunJob.folder``.
    - ``visit`` changes when the user comes back from another screen. States can be new ones then.
    """

    task: OpenTask
    opened: OpenBackup = field(repr=False)
    read_states: Callable[[], Mapping[TaskKey, TaskState]] = field(repr=False)
    phase: Phase = "nothing"
    source: BackupSource | None = field(default=None, repr=False)
    snapshot: OpenBackupSnapshot | None = field(default=None, repr=False)
    version: int | None = None
    answer: NewestAnswer | None = None
    asks_newest: bool = False
    here: str = ""
    folder: Path = field(default_factory=Path)
    visit: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class BarFacts:
    """What the bar shows about a task.

    - ``button`` is what the button reads, and ``letter`` the key that does the same: r, b or x.
      Without a letter the button can't be pressed.
    - ``folder_name`` is the folder that the task makes, in ``place``. ``refusal`` says why not.
    - ``changed`` names an option that is not as usual, with its ``value``.
    """

    readiness: Readiness | None = None
    button: str = ""
    letter: str = ""
    way_out: bool = False
    folder_name: str = ""
    place: Path | None = None
    refusal: str = ""
    changed: str = ""
    value: str = ""


def _as_it_is(look: Callable[[], _Answer]) -> Callable[[], _Answer]:
    return look


@dataclass(slots=True, eq=False)
class _FolderLook:
    """A look at the folder to save in that goes on, and what is asked of it.

    ``again`` is True when the disk can have changed since the last look has begun.
    ``around`` gets the look together with its repeats, as one.
    """

    wanted: Hashable
    look: Callable[[], Any]
    take: Callable[[Any], None]
    around: Callable[[Callable[[], Any]], Callable[[], Any]]
    again: bool = True
    worker: Worker[None] | None = None

    @property
    def goes_on(self) -> bool:
        """Whether it will still take what it finds. A stopped one can have never begun."""

        worker = self.worker
        return worker is not None and not (worker.is_finished or worker.is_cancelled)

    def find_out(self) -> Any:
        """Look until nothing asks for another look. Runs in a thread."""

        while True:
            cancellation_point()
            self.again = False
            found = self.look()
            if not self.again:
                return found


class TaskPanel(Vertical):
    """One task on an opened backup: everything at the right of the slab "Backup".

    OpenDesk gives it ``facts``. ``show_task`` is called after each change of them, but only while
    this task is in front. The panel gives back ``bar``, and posts what it asks for.
    """

    HAS_OPTIONS: ClassVar[bool] = False
    # What stands beside the question of the options.
    OPTIONS_NOTE: ClassVar[str] = "most backups need none of these"

    facts: reactive[DeskFacts | None] = reactive(None, bindings=True)
    bar: reactive[BarFacts] = reactive(BarFacts())

    class BarChanged(Message):
        """The bar has something else to show for this task."""

        def __init__(self, task: str | None, bar: BarFacts) -> None:
            super().__init__()
            self.task = task
            self.bar = bar

    class BackupChanged(Message):
        """The panel changed something in ``facts.opened``, which may have to be read again."""

    class ChangesStored(Message):
        """Nothing that the user changed is on its way into the task any more."""

    class SheetsAsked(Message):
        """The user wants to load sheets of this backup, or those for its signing key."""

        def __init__(self, *, signing_key: bool = False) -> None:
            super().__init__()
            self.signing_key = signing_key

    class TaskAsked(Message):
        """Another task of this backup shall come to the front."""

        def __init__(self, task: OpenTask) -> None:
            super().__init__()
            self.task = task

    def __init__(self, id: str | None = None, *, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._visit = 0
        self._options: OptionsDialog | None = None
        # What the look at the folder was for.
        self._looked_at: Hashable = None
        self._folder_look: _FolderLook | None = None
        self._review: Literal["no", "asked", "passed on"] = "no"

    @property
    def offers_options(self) -> bool:
        """Whether the options do something now. A backup that is locked or sealed has them too."""

        return self.HAS_OPTIONS and self.facts is not None and self.facts.source is not None

    @property
    def is_changing(self) -> bool:
        """Whether something that the user changed is still on its way into the task."""

        changes = (each for each in self.workers if each.node is self and each.group in _CHANGES)
        return any(not (change.is_finished or change.is_cancelled) for change in changes)

    # For the panel to override

    @property
    def offers_add(self) -> bool:
        """Whether the key ``a`` does something here. Announce a change of it with a reactive."""

        return False

    def add(self) -> None:
        """The key ``a`` was pressed somewhere on the desk, while this panel is on screen."""

    def offers_changes(self, *, only: bool) -> bool:
        """Whether the key ``c`` can list ``only`` what is new or changed, or else all files again.

        Announce a change of it with a reactive.
        """

        return False

    def show_changes(self, *, only: bool) -> None:
        """That key was pressed somewhere on the desk, while this panel is on screen."""

    @property
    def just_typed(self) -> str:
        """Words for what was typed here and no task has yet, as in DeskScreen."""

        return ""

    def show_task(self) -> None:
        """Show the task as it is now. The backup may be closed, locked or still being read."""

    def go_on(self) -> None:
        """The button of the bar was pressed, or its key."""

    def change_folder(self) -> None:
        """The user wants to save somewhere else. Offered while the bar has a folder."""

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        """The options that few people need, as they are now."""

        return ()

    def step_option(self, key: str, step: int) -> TaskIssue | None:
        """Change the option with this key to the value after it (1) or before it (-1)."""

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        """The dialog for an option whose files the user chooses."""

        raise NotImplementedError(key)

    def store_option(self, key: str, paths: tuple[Path, ...]) -> TaskIssue | None:
        """Take what the user chose in that dialog."""

    @property
    def can_review(self) -> Review:
        """Whether the last look can open. When it can't, the bar says what has to be done."""

        return "no"

    async def last_look(self, facts: DeskFacts) -> RunJob | None:
        """Look once more at the disk, and make the job. None when that shows a reason not to.

        A change of the task starts it anew. So what it takes from the task at its start is what
        is on screen when the last look opens.
        """

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        """Go on after the run that this panel asked for. ``act`` is what the user chose there."""

    # For the panel to use

    @property
    def desk(self) -> TaskScreen:
        """The screen that this panel is on. It opens the dialogs, and says what can't be done."""

        screen = self.screen
        assert isinstance(screen, TaskScreen)
        return screen

    def task_state(self, kind: type[_State]) -> _State:
        """The task as the app has it now. Only after ``facts`` came."""

        assert self.facts is not None
        return require_state(self.facts.read_states()[self.facts.task], kind)

    def more_options(self) -> None:
        """Open the options. A second key can arrive before the first one has opened its own."""

        if not self.screen.is_active:
            return
        self._options = OptionsDialog(
            "More options",
            self.OPTIONS_NOTE,
            rows=self.option_rows,
            step=self.step_option,
            ask=self.ask_option,
            store=self.store_option,
        )
        self.desk.ask(self._options, self._forget_options)

    def look_at_folder(
        self,
        wanted: Hashable,
        look: Callable[[], _Answer],
        take: Callable[[_Answer | None], None],
        *,
        around: Callable[[Callable[[], _Answer]], Callable[[], _Answer]] = _as_it_is,
    ) -> None:
        """Look at the folder to save in, in a thread, and take what was found.

        This is called at each change of the task, and looks only when ``wanted`` is something
        else, or when the user comes back from another screen: the disk can have changed then.
        ``take`` gets None when a look begins.

        A look at the same folder that still goes on is not stopped: at many pages it takes long.
        It is done once more when it ends, and only what that finds is taken. ``around`` can wrap
        both as one look, to keep what the first has scanned for the second.
        """

        if (wanted, self._visit) == self._looked_at:
            return
        self._looked_at = wanted, self._visit
        take(None)
        going_on = self._folder_look
        if going_on is not None and going_on.goes_on and going_on.wanted == wanted:
            going_on.look, going_on.take, going_on.again = look, take, True
            return
        self._folder_look = _FolderLook(wanted, look, take, around)
        self._folder_look.worker = self._find_out(self._folder_look)

    def ask_for_review(self) -> None:
        """The user wants to go on to the last look. A second press changes nothing."""

        if self._review == "no":
            self._review = "asked"
            self.review_again()

    def review_again(self) -> None:
        """Call this at the end of each change. An answer that was asked for goes with it.

        What the user changes after the press is in the last look. When something has to be done
        first, the press is forgotten, and the bar says what it is. Before a worker of ``_CHANGES``
        has ended there is no last look.
        """

        if self._review != "asked":
            return
        facts = self.facts
        # What a worker did to the backup is in the next facts.
        is_late = facts is not None and facts.opened.snapshot is not facts.snapshot
        can_review = "later" if self.is_changing or is_late else self.can_review
        if can_review == "now" and facts is not None:
            self._look_and_go_on(facts)
            return
        if can_review == "later":
            self.workers.cancel_group(self, "approve")
        else:
            self._forget_review()

    async def look_once_more(self, facts: DeskFacts, look: Callable[[], _Answer]) -> _Answer | None:
        """The last look at the pages, in a thread, before a run is asked for.

        A look that is given up keeps the turn until its thread has ended.
        None when it fails, for example because their drive was unplugged. The user is told.
        """

        found = None
        with Attempt() as attempt:
            async with facts.opened.turn:
                found = await ExecutionControl().run_in_thread(look)
        if attempt.error is not None and self.facts is facts:
            self.desk.tell("The pages can't be read. Is their drive still connected?")
        return found

    def take_source(self, opened: OpenBackup, paths: tuple[Path, ...]) -> None:
        """Open what the user chose in the options instead. Without files it is typed as text."""

        if paths:
            self.read_from(opened, paths)
        else:
            text = opened.source.text if opened.source is not None else None
            self.app.push_screen(PasteDialog(text or ""), partial(self._take_text, opened))

    def _take_text(self, opened: OpenBackup, text: str | None) -> None:
        if text is not None:
            opened.load(BackupSource("text", text=text))
            self.post_message(self.BackupChanged())

    @work(group="option", exclusive=True, description="Look at the chosen files")
    async def read_from(self, opened: OpenBackup, paths: tuple[Path, ...]) -> None:
        number = opened.number
        source = await asyncio.to_thread(source_from_files, paths)
        if opened.number != number:
            # Another backup was opened meanwhile. That was the later choice.
            return
        opened.load(source)
        self.post_message(self.BackupChanged())

    @work(group="option", exclusive=True, description="Look at the file with the signatures")
    async def take_signatures(self, opened: OpenBackup, paths: tuple[Path, ...]) -> None:
        """Read the signatures from these files, or without any from the backup itself."""

        number = opened.number
        found = await asyncio.to_thread(signatures_in, paths)
        if opened.number != number:
            # Another backup was opened meanwhile. They are not for that one.
            return
        if found.issue is not None:
            self.desk.tell(found.issue.message)
            return
        opened.use_signatures(text=found.text, codes=found.codes)
        self.post_message(self.BackupChanged())

    # How it works

    def watch_facts(self, facts: DeskFacts | None) -> None:
        if facts is None:
            return
        if facts.task != self.id:
            # The press was for the task that was in front.
            self._forget_review()
            return
        if facts.visit != self._visit:
            self._visit = facts.visit
            if self._review == "passed on":
                self._review = "no"
        if self._options is not None:
            # A file that was chosen in there is looked at after the choice.
            self._options.rows = self.option_rows()
        self.show_task()

    def _forget_options(self, _answer: None) -> None:
        self._options = None

    @work(group="folder", exclusive=True, description="Look at the folder to save in")
    async def _find_out(self, asked: _FolderLook) -> None:
        try:
            # The thread can have ended just before another look was asked for.
            while asked.again:
                look = asked.around(asked.find_out)
                found = await ExecutionControl().run_in_thread(look)
                if not asked.again:
                    asked.take(found)
        finally:
            # The look holds the task, with its passphrase and what it has decrypted.
            if self._folder_look is asked:
                self._folder_look = None

    @on(Worker.StateChanged)
    def wait_for_change(self, event: Worker.StateChanged) -> None:
        if event.worker.group in _CHANGES:
            self.review_again()
            if not self.is_changing:
                self.post_message(self.ChangesStored())

    def _forget_review(self) -> None:
        if self._review == "asked":
            self.workers.cancel_group(self, "approve")
            self._review = "no"

    @work(group="approve", exclusive=True, description="Look once more before the last look")
    async def _look_and_go_on(self, facts: DeskFacts) -> None:
        job = await self.last_look(facts)
        if self.is_changing:
            # What was looked at is not what the user wants. It is looked at again after that.
            return
        if job is None:
            self._review = "no"
        elif self.screen.is_active:
            self._review = "passed on"
            self.post_message(TaskScreen.RunAsked(job))
        # Else a dialog lies over the desk. It is still asked for, and looked at again after that.

    def watch_bar(self, bar: BarFacts) -> None:
        self.post_message(self.BarChanged(self.id, bar))


class PrintingPanel(TaskPanel):
    """A task that prints PDFs. The slab "Prints" shows them, and one page of the lit one."""

    documents: reactive[tuple[DocumentRow, ...]] = reactive(())
    lit_document: reactive[DocumentKind] = reactive[DocumentKind]("backup")
    page: reactive[Document | None] = reactive(None)
    design_words: reactive[str] = reactive("")
    paper_words: reactive[str] = reactive("")

    # For the panel to override

    def show_page(self) -> None:
        """Call ``draw_page`` for the lit PDF. The backup may be closed."""

    def step_print(self, *, design: int = 0, paper: int = 0) -> None:
        """Take the next design or paper size (1), or the one before (-1)."""

    # For the panel to use

    def prints(self, documents: PanelDocuments, *, planned: bool = False) -> Vertical:
        """The slab. While the count of pages can still change when they are made: ``planned``."""

        view = PageView().data_bind(document=PrintingPanel.page)
        view.planned = planned
        return prints_slab(
            view,
            documents.data_bind(PrintingPanel.documents),
            design=Words().data_bind(words=PrintingPanel.design_words),
            paper=Words().data_bind(words=PrintingPanel.paper_words),
        )

    @work(group="page", exclusive=True, description="Read how a page looks")
    async def draw_page(
        self, draw: Callable[[DocumentPages], Document], document: DocumentPages
    ) -> None:
        self.page = await asyncio.to_thread(draw, document)

    # How it works

    def watch_lit_document(self) -> None:
        self.show_page()

    @on(ListView.Highlighted, "PanelDocuments")
    def look_at_document(self, event: ListView.Highlighted) -> None:
        event.stop()
        if isinstance(event.item, DocumentItem):
            self.lit_document = event.item.document.kind

    @on(DocumentList.DesignStepped)
    def change_design(self, event: DocumentList.DesignStepped) -> None:
        event.stop()
        self.step_print(design=event.step)
        self.show_task()

    @on(PanelDocuments.PaperStepped)
    def change_paper(self, event: PanelDocuments.PaperStepped) -> None:
        event.stop()
        self.step_print(paper=1)
        self.show_task()


def list_backups(
    folder: Path, *, read_folder: Callable[[Path], FolderListing] = list_folder
) -> FolderListing:
    """What the picker shows of a folder in which the user looks for the pages of a backup."""

    return mark_backup_files(read_folder(folder))


class TaskBar(Horizontal):
    """The bar at the bottom: whether the task can go on, where it saves, and the loud button."""

    facts: reactive[BarFacts] = reactive(BarFacts())
    folder: reactive[Path] = reactive(Path)

    sign: reactive[str] = reactive("")
    ready: reactive[str] = reactive("")
    folder_name: reactive[str] = reactive("")
    arrow: reactive[str] = reactive("")
    place: reactive[Path | None] = reactive(None)
    refusal: reactive[str] = reactive("", toggle_class="-refused")
    changed: reactive[str] = reactive("")
    value: reactive[str] = reactive("")
    button: reactive[str] = reactive("")
    letter: reactive[str] = reactive("")
    waits: reactive[bool] = reactive(True)

    def compose(self) -> ComposeResult:
        yield Words(classes="sign").data_bind(words=TaskBar.sign)
        yield Words(classes="ready").data_bind(words=TaskBar.ready)
        yield Words(classes="to").data_bind(words=TaskBar.arrow)
        yield Words(classes="folder-name").data_bind(words=TaskBar.folder_name)
        with Horizontal(classes="place"):
            yield SavePlace().data_bind(
                place=TaskBar.place, shown_folder=TaskBar.folder, refusal=TaskBar.refusal
            )
        yield NamedValue(classes="changed").data_bind(words=TaskBar.changed, value=TaskBar.value)
        yield GoOnButton().data_bind(
            words=TaskBar.button, shortcut=TaskBar.letter, disabled=TaskBar.waits
        )

    def watch_facts(self, facts: BarFacts) -> None:
        readiness = facts.readiness
        self.sign = READY_SIGNS[readiness.kind] if readiness is not None else ""
        self.ready = readiness.words if readiness is not None else ""
        self.arrow = "→" if facts.folder_name else ""
        self.folder_name = facts.folder_name
        self.place, self.refusal = facts.place, facts.refusal
        self.changed, self.value = facts.changed, facts.value
        self.button, self.letter = facts.button, facts.letter
        self.waits = not facts.letter
        self.set_class(readiness is not None and readiness.kind == "asks", "-asks")
        self.set_class(readiness is not None and readiness.kind == "wrong", "-wrong")
        self.set_class(facts.way_out, "-way-out")
        self.set_class(not facts.folder_name, "-no-folder")
        self.set_class(not facts.button, "-no-button")


__all__ = [
    "BarFacts",
    "DeskFacts",
    "PrintingPanel",
    "Review",
    "TaskBar",
    "TaskPanel",
    "list_backups",
]
