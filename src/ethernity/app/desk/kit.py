"""Recovery kit: which of the two, how it is printed and where the PDF is saved."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Literal

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Footer, Label, ListItem, ListView, Static

from ethernity.app.desk.controls import DocumentList
from ethernity.app.desk.dialogs import DeskDialog, Masthead, OptionsDialog, TaskScreen
from ethernity.app.desk.parts import BackupDocuments, GoOnButton, NamedValue, Words
from ethernity.app.desk.picker import FolderLine, Picker
from ethernity.app.desk.pictures import Document, PageView
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.output_paths import open_documents
from ethernity.core.app_paths import user_cache_dir_path
from ethernity.core.execution_control import ExecutionControl
from ethernity.page_sizes import paper_size_display_name, resolve_paper_size
from ethernity.tasks.design_preview import create_design_preview
from ethernity.tasks.endings import StoryAct
from ethernity.tasks.endings.kit import KitStories
from ethernity.tasks.file_summary import display_path, format_count
from ethernity.tasks.kit import (
    KIT_KINDS,
    ApprovedKit,
    KitCount,
    KitCountKey,
    KitKind,
    KitPlace,
    KitVariant,
    PrintKitTaskState,
    count_kit,
    kit_readiness,
    look_at_kit_place,
)
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.page_plan import DocumentPages, DocumentRow, PagePlan, document_rows
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.run_ending import RunEnding
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_types import TaskKey, TaskState, require_state

_Counts = Mapping[KitCountKey, KitCount]

_CHOOSE = Binding.Group("choose", compact=True)
_SIGNS = {"ready": "✓", "counting": "✓", "asks": "·", "wrong": "×"}


def _folder_here() -> Path:
    """The folder that the app was started in, which can be gone by now."""

    try:
        return Path.cwd()
    except OSError:
        return Path.home()


class KindCard(ListItem):
    """One of the two kits, with its pages and what it is for."""

    pages: reactive[str] = reactive("")

    def __init__(self, kind: KitKind) -> None:
        super().__init__()
        self.kind = kind

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Label(self.kind.name, classes="name")
            yield Words(classes="pages").data_bind(words=KindCard.pages)
        yield Label(self.kind.words, classes="words")


class KindList(ListView):
    """The two kits. The lit one is the one that is made."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_CHOOSE),
        Binding("down", "cursor_down", "down", group=_CHOOSE),
        Binding("enter", "screen.review", "continue", key_display="enter"),
    ]

    class ReviewAsked(Message):
        """The user wants to go on. Whatever was chosen here before has arrived."""


class KitFilePlace(Static):
    """Whether the PDF is new or replaces one, and where when that is not the folder on show."""

    place: reactive[KitPlace | None] = reactive(None)
    shown_folder: reactive[Path] = reactive(Path)
    refusal: reactive[str] = reactive("")

    def render(self) -> Content:
        if self.refusal or self.place is None:
            return Content(shown_text(self.refusal))
        taken = self.place.found == "taken"
        folder = self.place.path.parent
        if folder == self.shown_folder:
            return Content("replaces the one here" if taken else "new file here")
        words = "replaces the one in " if taken else "new file in "
        room = max(self.content_size.width - len(words) - 1, 1)
        shown = display_path(shown_text(str(folder)), max_chars=room)
        return Content(f"{words}{shown.rstrip('/')}/")


class Kit(TaskScreen):
    """A recovery kit for the browser.

    It asks ``read_states`` for the task whenever it needs it, and ``show_task`` works out again
    what is on screen after each change.

    What takes time runs beside the UI, with a copy of the task: ``count`` counts the pages of a
    kit, ``look_at_place`` looks at the disk and ``open_pdfs`` starts the viewer.
    """

    CSS_PATH = ["kit.tcss"]
    AUTO_FOCUS = "GoOnButton"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (120, "-usual"), (150, "-wide")]
    BINDINGS = [
        Binding("tab", "app.focus_next", "next"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "dismiss", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
        Binding("r", "review", "review pages", show=False),
        Binding("w", "change_folder", "change folder", show=False),
    ]

    folder: reactive[Path] = reactive(_folder_here, init=False)
    # The kits that were counted since the screen was opened.
    counts: reactive[_Counts] = reactive[_Counts](dict, init=False)
    lean_pages: reactive[str] = reactive("")
    scanner_pages: reactive[str] = reactive("")

    design_words: reactive[str] = reactive("")
    paper_words: reactive[str] = reactive("")
    documents: reactive[tuple[DocumentRow, ...]] = reactive(())
    page: reactive[Document | None] = reactive(None)

    place: reactive[KitPlace | None] = reactive(None, init=False)
    readiness: reactive[Readiness | None] = reactive(None, init=False)
    ready_sign: reactive[str] = reactive("")
    ready_words: reactive[str] = reactive("")
    file_name: reactive[str] = reactive("")
    refusal: reactive[str] = reactive("", toggle_class="-refused")
    counted_options: reactive[str] = reactive("")
    named_option: reactive[str] = reactive("")
    named_value: reactive[str] = reactive("")
    button_words: reactive[str] = reactive("")
    button_key: reactive[str] = reactive("")

    def __init__(
        self,
        read_states: Callable[[], Mapping[TaskKey, TaskState]],
        *,
        count: Callable[[PrintKitTaskState, KitVariant], KitCount] = count_kit,
        look_at_place: Callable[[PrintKitTaskState], KitPlace] = look_at_kit_place,
        open_pdfs: Callable[[tuple[Path, ...]], None] = open_documents,
    ) -> None:
        super().__init__(read_states)
        self._count = count
        self._look_at_place = look_at_place
        self._open_pdfs = open_pdfs
        self._place_is_new = False
        # What the last count was started for.
        self._counted: frozenset[KitCountKey] = frozenset()
        self._review: Literal["no", "asked", "passed on"] = "no"

    @property
    def task_state(self) -> PrintKitTaskState:
        """The kit as the app has it now."""
        return require_state(self.read_states()["kit"], PrintKitTaskState)

    @property
    def saved_settings(self) -> SettingsTaskState:
        return require_state(self.read_states()["settings"], SettingsTaskState)

    # What is where

    def compose(self) -> ComposeResult:
        yield Masthead("Recovery kit")
        yield FolderLine(classes="where").data_bind(Kit.folder)
        with Horizontal(classes="panels"):
            with Vertical(classes="slab kinds"):
                with Horizontal(classes="slab-head"):
                    yield Label("Recovery kit", classes="slab-title")
                    yield Label("works offline in any browser", classes="fact")
                lean, scanner = KIT_KINDS
                yield KindList(
                    KindCard(lean).data_bind(pages=Kit.lean_pages),
                    KindCard(scanner).data_bind(pages=Kit.scanner_pages),
                    initial_index=KIT_KINDS.index(
                        lean if self.task_state.variant == lean.variant else scanner
                    ),
                )
            yield from self.prints_panel()
        with Horizontal(classes="bar"):
            yield Words(classes="sign").data_bind(words=Kit.ready_sign)
            yield Words(classes="ready").data_bind(words=Kit.ready_words)
            yield Label("→", classes="to")
            yield Words(classes="file-name").data_bind(words=Kit.file_name)
            yield KitFilePlace().data_bind(Kit.place, Kit.refusal, shown_folder=Kit.folder)
            # The stylesheet shows the first in little room, and the second in a wide window.
            yield Words(classes="changed counted").data_bind(words=Kit.counted_options)
            yield NamedValue(classes="changed named").data_bind(
                words=Kit.named_option, value=Kit.named_value
            )
            yield GoOnButton().data_bind(words=Kit.button_words, shortcut=Kit.button_key)
        yield Footer(show_command_palette=False)

    def prints_panel(self) -> ComposeResult:
        with Vertical(classes="slab prints"):
            with Horizontal(classes="slab-head"):
                yield Label("Prints", classes="slab-title")
                yield from self.design_and_paper()
            yield PageView().data_bind(document=Kit.page)
            yield BackupDocuments().data_bind(Kit.documents)

    def design_and_paper(self) -> ComposeResult:
        with Horizontal(classes="fact"):
            yield Label("‹", classes="arrow")
            yield Words(classes="design").data_bind(words=Kit.design_words)
            yield Label("›", classes="arrow")
            yield Words(classes="paper").data_bind(words=Kit.paper_words)

    # Textual also calls the method of this name in DeskScreen.
    def on_screen_resume(self) -> None:
        if self._review == "passed on":
            self._review = "no"
        self.show_task()

    # The task

    def show_task(self) -> None:
        """Show the task as it is now, and start what has to be found out about it."""

        state = self.task_state
        self.design_words = state.design.title()
        self.paper_words = paper_size_display_name(state.paper_size)
        self.file_name = state.destination.name
        self._show_changed()
        if self.place is not None and self.place.path != state.destination:
            self.place = None
        self._show_counts()
        self._show_readiness()
        self._look_again()
        wanted = frozenset(state.count_key(kind.variant) for kind in KIT_KINDS)
        # Choosing the other kit wants the same two counts, so a count that runs goes on.
        if wanted != self._counted:
            self._counted = wanted
            self.count_pages(state.model_copy(deep=True))

    def _after(self, issue: TaskIssue | None) -> None:
        """Show what a choice has changed, and why it was refused."""

        if issue is not None:
            self._tell(issue.message)
        self.show_task()

    def _tell(self, words: str) -> None:
        self.notify(shown_text(words), severity="warning", markup=False)

    @on(ListView.Highlighted, "KindList")
    def choose_kind(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, KindCard) and event.item.kind.variant != self.task_state.variant:
            self.task_state.variant = event.item.kind.variant
            self.show_task()

    # Counting

    @work(group="count", exclusive=True, description="Count the pages of both kits")
    async def count_pages(self, state: PrintKitTaskState) -> None:
        """Count the chosen kit first, then the other one. Each stays known until the end."""

        for kind in sorted(KIT_KINDS, key=lambda kind: kind.variant != state.variant):
            if state.count_key(kind.variant) not in self.counts:
                counting = partial(self._count, state, kind.variant)
                count = await ExecutionControl().run_in_thread(counting)
                self.counts = {**self.counts, count.key: count}

    def watch_counts(self) -> None:
        self._show_counts()
        self._show_readiness()
        self._go_on_if_asked()

    @property
    def _known(self) -> KitCount | None:
        """What is known about the pages of the kit on screen."""
        return self.counts.get(self.task_state.count_key())

    @property
    def _plan(self) -> PagePlan:
        pages = self._known.pages if self._known is not None else None
        return PagePlan(documents=(DocumentPages(kind="kit", pages=pages),), exact=True)

    def _show_changed(self) -> None:
        changed = [row for row in self.task_state.option_rows() if row.changed]
        count = f"{format_count(len(changed), 'option')} changed" if changed else ""
        self.counted_options = count
        one = len(changed) == 1
        self.named_option = changed[0].label if one else count
        self.named_value = changed[0].value if one else ""

    def _show_counts(self) -> None:
        state = self.task_state
        self.lean_pages = _pages_words(self.counts.get(state.count_key("lean")))
        self.scanner_pages = _pages_words(self.counts.get(state.count_key("scanner")))
        self.documents = document_rows(self._plan, counting=self._known is None)
        self.draw_page(state.model_copy(deep=True), self._plan.documents[0])

    # Whether it can be made

    def _look_again(self) -> None:
        self._place_is_new = False
        self.look_at_disk(self.task_state.model_copy(deep=True))

    @work(group="place", exclusive=True, description="Look at the place of the PDF")
    async def look_at_disk(self, state: PrintKitTaskState) -> None:
        self.place = await asyncio.to_thread(self._look_at_place, state)
        self._place_is_new = True
        self._show_readiness()
        self._go_on_if_asked()

    def _show_readiness(self) -> None:
        readiness = kit_readiness(self.task_state, self._known, self.place)
        self.readiness = readiness
        self.ready_sign = _SIGNS[readiness.kind]
        self.ready_words = readiness.words
        wrong = readiness.kind == "wrong"
        self.refusal = (readiness.detail or "") if wrong else ""
        self.set_class(wrong, "-wrong")
        self.set_class(readiness.way_out is not None, "-way-out")
        self.set_class(self.place is not None and self.place.found == "taken", "-replaces")
        if readiness.way_out is not None:
            self.button_words, self.button_key = readiness.way_out.label, "w"
        else:
            counting = readiness.kind == "counting"
            self.button_words = "Counting pages" if counting else "Review pages"
            self.button_key = "" if counting else "r"

    @on(Button.Pressed)
    def go_on(self) -> None:
        if self.readiness is not None and self.readiness.way_out is not None:
            self.action_change_folder()
        else:
            self.action_review()

    def action_review(self) -> None:
        # A kit chosen in the same instant comes from the list. This goes the same way, behind it.
        self.query_one(KindList).post_message(KindList.ReviewAsked())

    @on(KindList.ReviewAsked)
    def ask_for_review(self) -> None:
        """Look at the disk once more. A file can have appeared since the last time."""

        if self._review == "no":
            self._review = "asked"
            self._look_again()

    def _go_on_if_asked(self) -> None:
        """Answer the wish for a review, once the disk was looked at and the pages are counted."""

        place, readiness = self.place, self.readiness
        if self._review != "asked" or not self._place_is_new or place is None or readiness is None:
            return
        if readiness.blocks:
            self._review = "no"
            self._tell(readiness.detail or readiness.words)
        elif readiness.kind == "ready":
            self._review = "passed on"
            job = kit_job(self.task_state, self._plan, place, self.folder)
            self.post_message(self.RunAsked(job))

    # Prints

    @work(group="page", exclusive=True, description="Read how a page looks")
    async def draw_page(self, state: PrintKitTaskState, document: DocumentPages) -> None:
        self.page = await asyncio.to_thread(_drawn, state, document)

    @on(DocumentList.DesignStepped)
    def change_design(self, event: DocumentList.DesignStepped) -> None:
        self.task_state.step_design(self.saved_settings.available_designs, event.step)
        self.show_task()

    def action_next_paper(self) -> None:
        self.task_state.next_paper()
        self.show_task()

    @work(group="sample", exclusive=True, description="Make a sample PDF and open it")
    async def action_open_sample(self) -> None:
        state = self.task_state
        paper = resolve_paper_size(state.paper_size)
        samples = user_cache_dir_path() / "design-previews"
        try:
            pdf = await asyncio.to_thread(create_design_preview, state.design, paper, samples)
            await asyncio.to_thread(self._open_pdfs, (pdf,))
        except (OSError, RuntimeError, ValueError):
            self._tell("The sample can't be opened.")

    # Dialogs and other places

    def _ask(self, dialog: DeskDialog, take: Callable[..., None] | None = None) -> None:
        """Open a dialog. A second key can arrive before the first one has opened its own."""

        if self.is_active:
            self.app.push_screen(dialog, take)

    def action_change_folder(self) -> None:
        file = self.task_state.destination
        self._ask(Picker("Save the kit as", takes="save", chosen=file, name=file.name), self._save)

    def _save(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self.task_state.output_path = paths[0]
            self.show_task()

    def action_more_options(self) -> None:
        self._ask(
            OptionsDialog(
                "More options",
                "most kits need none of these",
                rows=lambda: self.task_state.option_rows(),
                step=self._step_option,
                ask=_nothing_to_ask,
                store=_nothing_to_store,
            )
        )

    def _step_option(self, key: str, step: int) -> TaskIssue | None:
        issue = self.task_state.step_option(key, step)
        # The pages and the bar are in view behind the dialog.
        self.show_task()
        return issue

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act == "choose_folder":
            self.action_change_folder()
        elif act == "larger_codes":
            self.action_more_options()
        elif act == "look_again":
            self._review = "no"
            self.action_review()
        super().go_on_after(ending, act)


def _pages_words(count: KitCount | None) -> str:
    if count is None:
        return "counting"
    return "pages not known" if count.pages is None else format_count(count.pages, "page")


def _nothing_to_ask(key: str) -> DeskDialog[tuple[Path, ...]]:
    raise LookupError(f"no option of a kit is picked: {key}")


def _nothing_to_store(key: str, _paths: tuple[Path, ...]) -> TaskIssue | None:
    raise LookupError(f"no option of a kit is picked: {key}")


def kit_job(state: PrintKitTaskState, plan: PagePlan, place: KitPlace, folder: Path) -> RunJob:
    """What the run screen needs to ask about this kit and to make it.

    ``place`` is what was on the disk just now. The question and what the run may do both come from
    it. ``folder`` is where the user is.
    """

    approved = ApprovedKit.of(state, may_replace=place.found == "taken")
    return RunJob(
        task="kit",
        folder=folder,
        state=approved,
        stories=KitStories.of(approved, plan.pages),
        secrets=(),
        plan=plan,
        draw=partial(_drawn, state.model_copy(deep=True)),
        places=(approved.output_path,),
    )


def _drawn(state: PrintKitTaskState, document: DocumentPages) -> Document:
    printed = PrintedDocument("kit", made_by="kit")
    page = page_sketch(state.design, state.paper_size, printed, 1, document.pages)
    return Document(kind="kit", page=page, name="KIT", pages=document.pages)


__all__ = ["Kit", "kit_job"]
