"""Choose a printable recovery kit and review the exact file it will write."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import NamedTuple

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.reactive import reactive
from textual.widgets import Label, ListItem, ListView, Static

from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan, document_rows
from ethernity.app.desk.readiness import Readiness, cannot_save
from ethernity.app.desk.screens.kit_ending import KitStories
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.task_types import TaskModels
from ethernity.app.desk.widgets.choices import CANNOT_STEP, ChoiceRow, step_through
from ethernity.app.desk.widgets.dialogs import Masthead, OptionsDialog, ReviewRequest, TaskScreen
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.parts import BarButton, ReviewBar, Words
from ethernity.app.desk.widgets.picker import FolderLine, Picker
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.kit import service as kit
from ethernity.jobs.shared.file_summary import display_path, format_count
from ethernity.jobs.shared.issues import TaskIssue


class KitKind(NamedTuple):
    variant: kit.KitVariant
    name: str
    words: str


KIT_KINDS = (
    KitKind("lean", "Paste text", "Type or paste what you read off the pages."),
    KitKind(
        "scanner",
        "Paste text and scan QR codes",
        "Reads the codes with a camera. Prints more pages.",
    ),
)
_AUTOMATIC = kit.DEFAULT_KIT_CHUNK_SIZE
_SIZES = (*range(512, kit.HIGHER_CORRECTION_CHUNK_SIZE, 256), _AUTOMATIC)
_CHOOSE = Binding.Group("choose", compact=True)


def option_rows(state: kit.KitRequest) -> tuple[ChoiceRow, ...]:
    size = state.chunk_size
    current = size or _AUTOMATIC
    return (
        ChoiceRow(
            key="chunk_size",
            label="QR code density",
            value="automatic" if size is None else f"{size} bytes",
            hint="Less: more pages, coarser codes"
            if size is None
            else "Test a scan of your own size",
            changed=size is not None,
            can_go_down=current > min(_SIZES),
            can_go_up=current < max(_SIZES),
        ),
    )


def step_option(state: kit.KitRequest, key: str, step: int) -> TaskIssue | None:
    value = step_through(_SIZES, state.chunk_size or _AUTOMATIC, step)
    if key != "chunk_size" or value is None:
        return CANNOT_STEP
    state.chunk_size = None if value == _AUTOMATIC else value
    return None


class KindCard(ListItem):
    def __init__(self, kind: KitKind) -> None:
        self.variant = kind.variant
        self.pages = Words(classes="pages")
        super().__init__(
            Horizontal(Label(kind.name, classes="name"), self.pages),
            Label(kind.words, classes="words"),
        )

    def show_count(self, result: kit.KitCount | None) -> None:
        if result is None:
            self.pages.words = "counting"
        elif result.pages is None:
            self.pages.words = "pages not known"
        else:
            self.pages.words = format_count(result.pages, "page")


class KindList(ListView):
    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_CHOOSE),
        Binding("down", "cursor_down", "down", group=_CHOOSE),
        Binding("enter", "screen.review", "continue", key_display="enter"),
    ]


def _current_folder() -> Path:
    try:
        return Path.cwd()
    except OSError:
        return Path.home()


class KitFilePlace(Static):
    shown_folder = reactive(_current_folder)
    place: reactive[kit.KitPlace | None] = reactive(None)
    refusal = reactive("")

    def render(self) -> Content:
        if self.refusal or self.place is None:
            return Content(shown_text(self.refusal))
        prefix = "replaces the one" if self.place.found == "taken" else "new file"
        folder = self.place.path.parent
        if folder == self.shown_folder:
            return Content(f"{prefix} here")
        room = max(1, self.content_size.width - len(prefix) - len(" in /"))
        path = display_path(shown_text(str(folder)), max_chars=room)
        return Content(f"{prefix} in {path.rstrip('/')}/")


def kit_readiness(
    state: kit.KitRequest, count: kit.KitCount | None, place: kit.KitPlace | None
) -> Readiness:
    selected = count if count and count.key == state.count_key() else None
    if selected and selected.problem:
        title = {
            "SETTINGS_FILE_UNUSABLE": "Settings can't be read",
            "KIT_CODES_TOO_LARGE": "Check your options",
            "KIT_PAGES_NOT_COUNTED": "Pages can't be counted",
        }[selected.problem.code]
        return Readiness(title, "wrong", True, detail=selected.problem.message)
    if place and place.problem:
        return cannot_save(place.problem)
    if selected and selected.pages is not None:
        return Readiness(f"1 PDF, {format_count(selected.pages, 'page')}", "ready", False)
    return Readiness("1 PDF, counting pages", "counting", False)


def _plan(count: kit.KitCount | None) -> PagePlan:
    document = DocumentPages(kind="kit", pages=count.pages if count else None)
    return PagePlan(documents=(document,), exact=True)


class Kit(TaskScreen):
    CSS_PATH = ["../styles/kit.tcss"]
    AUTO_FOCUS = "GoOnButton"
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (120, "-usual"), (150, "-wide")]
    BINDINGS = [
        Binding("w", "change_folder", "change folder"),
        Binding("tab", "app.focus_next", "next"),
        Binding("m", "more_options", "more options"),
        Binding("escape", "dismiss", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
        Binding("r", "review", "review pages", show=False),
    ]
    folder = reactive(_current_folder, init=False)

    def __init__(self, tasks: TaskModels) -> None:
        super().__init__(tasks)
        self.cards = {kind.variant: KindCard(kind) for kind in KIT_KINDS}
        self.kinds = KindList(
            *self.cards.values(), initial_index=list(self.cards).index(tasks.kit.variant)
        )
        self.preview = PrintPreview(tell=self.tell)
        self.destination = KitFilePlace()
        self.bar = ReviewBar(self.destination, single_file=True)
        self._count_keys: tuple[kit.KitCountKey, ...] = ()
        self.counts: dict[kit.KitCountKey, kit.KitCount] = {}
        self.review = ReviewRequest()

    def compose(self) -> ComposeResult:
        yield Masthead("Recovery kit")
        yield FolderLine(classes="where").data_bind(Kit.folder)
        with Horizontal(classes="panels"):
            with Vertical(classes="slab kinds"):
                yield Horizontal(
                    Label("Recovery kit", classes="slab-title"),
                    Label("works offline in any browser", classes="fact"),
                    classes="slab-head",
                )
                yield self.kinds
            yield self.preview
        self.destination.data_bind(shown_folder=Kit.folder)
        yield self.bar
        yield KeyRow()

    def on_screen_resume(self) -> None:
        self.review.resume()
        self._inspect()
        self._print_settings_changed()

    @on(ListView.Highlighted, "KindList")
    def select_kit(self) -> None:
        card = self.kinds.highlighted_child
        if isinstance(card, KindCard) and card.variant != self.tasks.kit.variant:
            self.tasks.kit.variant = card.variant
            self._show_pages()

    @on(PrintPreview.Step)
    def change_print(self, event: PrintPreview.Step) -> None:
        step_print_choice(self.tasks.kit, self.tasks.settings, event.field, event.step)
        self._print_settings_changed()

    def _print_settings_changed(self) -> None:
        state = self.tasks.kit
        self.bar.destination(state.destination.name, option_rows(state))
        keys = tuple(state.count_key(v) for v in self.cards)
        if keys != self._count_keys:
            self._count_keys = keys
            self._count_both(state.model_copy())
            for variant, card in self.cards.items():
                card.show_count(self.counts.get(state.count_key(variant)))
        self._show_pages()

    @work(group="count", exclusive=True, description="Count the pages")
    async def _count_both(self, request: kit.KitRequest) -> None:
        for variant in sorted(self.cards, key=lambda v: v != request.variant):
            key = request.count_key(variant)
            if key not in self.counts:
                calculate = partial(kit.count_kit, request, variant)
                count = await ExecutionControl().run_in_thread(calculate)
                self.counts[key] = count
                self.cards[variant].show_count(count)
                if variant == self.tasks.kit.variant:
                    self._show_pages()

    def action_review(self) -> None:
        # Apply any preceding cursor movement before checking the file for approval.
        self.kinds.call_later(self._request_review)

    def _request_review(self) -> None:
        if self.review.ask():
            self._inspect()

    def _inspect(self) -> None:
        self.destination.place = None
        self._read_file(self.tasks.kit.model_copy())

    @work(group="place", exclusive=True, description="Check the kit destination")
    async def _read_file(self, request: kit.KitRequest) -> None:
        self.destination.place = await asyncio.to_thread(kit.look_at_kit_place, request)
        self._status()

    def _show_pages(self) -> None:
        state = self.tasks.kit
        count = self.counts.get(state.count_key())
        plan = _plan(count)
        self.preview.show_plan(
            document_rows(plan, counting=count is None),
            plan.documents,
            DrawPage(state.design, state.paper_size, "kit"),
        )

        self._status()

    def _status(self) -> None:
        state = self.tasks.kit
        count = self.counts.get(state.count_key())
        place = self.destination.place
        status = kit_readiness(state, count, place)
        self.destination.refusal = (status.detail or "") if status.kind == "wrong" else ""
        self.bar.show_readiness(status, self.destination.refusal)
        self.bar.set_class(bool(place and place.found == "taken"), "-replaces")
        if status.way_out:
            button = BarButton(status.way_out.label, "w", self.action_change_folder)
        elif status.kind == "counting":
            button = BarButton("Counting pages", "", self.action_review)
        else:
            button = BarButton("Review pages", "r", self.action_review)
        self.bar.button.choice = button

        if self.review.pending and place is not None:
            if status.blocks:
                self.review.cancel()
                self.tell(status.detail or status.words)
            elif status.kind == "ready":
                self.review.submit(self, kit_job(state, _plan(count), place, self.folder))

    def action_change_folder(self) -> None:
        path = self.tasks.kit.destination
        self.ask(
            Picker("Save the kit as", takes="save", chosen=path, name=path.name), self._save_as
        )

    def _save_as(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            self.tasks.kit.output_path = paths[0]
            self._inspect()
            self.bar.destination(paths[0].name, option_rows(self.tasks.kit))

    def action_more_options(self) -> None:
        def change(key: str, step: int) -> TaskIssue | None:
            issue = step_option(self.tasks.kit, key, step)
            self._print_settings_changed()
            return issue

        self.ask(
            OptionsDialog(
                "More options",
                "most kits need none of these",
                rows=lambda: option_rows(self.tasks.kit),
                step=change,
            )
        )

    def go_on_after(self, ending: RunEnding, act: StoryAct | None) -> None:
        if act == "look_again":
            self.review.resume()
            self.action_review()
        elif act == "larger_codes":
            self.action_more_options()
        elif act == "choose_folder":
            self.action_change_folder()
        super().go_on_after(ending, act)


def kit_job(state: kit.KitRequest, plan: PagePlan, place: kit.KitPlace, folder: Path) -> RunJob:
    """Bind the overwrite permission and the review text to the same observation."""
    request = state.model_copy(
        update={"output_path": place.path, "may_replace": place.found == "taken"}
    )
    return RunJob(
        task="kit",
        state=request,
        folder=folder,
        plan=plan,
        places=(place.path,),
        stories=KitStories.of(request, plan.pages),
        draw=DrawPage(request.design, request.paper_size, "kit"),
        told=frozenset({"KIT_OUTPUT_EXISTS"}),
        secrets=(),
    )
