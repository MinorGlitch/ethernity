"""What a task on an opened backup is built on: its panel, and the bar below all of them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import ClassVar, TypeVar

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import ListView

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.controls import DocumentItem, DocumentList
from ethernity.app.desk.dialogs import DeskDialog
from ethernity.app.desk.parts import (
    GoOnButton,
    NamedValue,
    PanelDocuments,
    SavePlace,
    Words,
    prints_slab,
)
from ethernity.app.desk.paste import PasteDialog
from ethernity.app.desk.pictures import Document, PageView
from ethernity.tasks.backup_files import signatures_in, source_from_files
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.models import DocumentKind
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
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_State = TypeVar("_State", bound=TaskState)
_Answer = TypeVar("_Answer")

_SIGNS = {"ready": "✓", "counting": "✓", "asks": "●", "wrong": "×"}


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


class TaskPanel(Vertical):
    """One task on an opened backup: everything at the right of the slab "Backup".

    OpenDesk gives it ``facts``. ``show_task`` is called after each change of them, but only while
    this task is in front. The panel gives back ``bar``, and posts what it asks for.
    """

    HAS_OPTIONS: ClassVar[bool] = False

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

    @property
    def offers_options(self) -> bool:
        """Whether the options do something now. A backup that is locked or sealed has them too."""

        return self.HAS_OPTIONS and self.facts is not None and self.facts.source is not None

    # For the panel to override

    @property
    def offers_add(self) -> bool:
        """Whether the key ``a`` does something here. Announce a change of it with a reactive."""

        return False

    def add(self) -> None:
        """The key ``a`` was pressed somewhere on the desk, while this panel is on screen."""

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

    def more_options(self) -> None:
        """The user wants the options that few people need."""

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        """Go on after the run that this panel asked for. ``act`` is what the user chose there."""

    # For the panel to use

    def task_state(self, kind: type[_State]) -> _State:
        """The task as the app has it now. Only after ``facts`` came."""

        assert self.facts is not None
        return require_state(self.facts.read_states()[self.facts.task], kind)

    def ask(
        self, dialog: DeskDialog[_Answer], take: Callable[[_Answer | None], None] | None = None
    ) -> None:
        """Open a dialog. A second key can arrive before the first one has opened its own."""

        if self.screen.is_active:
            self.app.push_screen(dialog, take)

    def tell(self, words: str) -> None:
        self.notify(shown_text(words), severity="warning", markup=False)

    async def look_once_more(self, facts: DeskFacts, look: Callable[[], _Answer]) -> _Answer | None:
        """The last look at the pages, in a thread, before a run is asked for.

        None when it fails, for example because their drive was unplugged. The user is told.
        """

        found = None
        with Attempt() as attempt:
            async with facts.opened.turn:
                found = await asyncio.to_thread(look)
        if attempt.error is not None and self.facts is facts:
            self.tell("The pages can't be read. Is their drive still connected?")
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
            self.tell(found.issue.message)
            return
        opened.use_signatures(text=found.text, codes=found.codes)
        self.post_message(self.BackupChanged())

    # How it works

    def watch_facts(self, facts: DeskFacts | None) -> None:
        if facts is not None and facts.task == self.id:
            self.show_task()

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
        self.sign = _SIGNS[readiness.kind] if readiness is not None else ""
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


__all__ = ["BarFacts", "DeskFacts", "PrintingPanel", "TaskBar", "TaskPanel"]
