"""The first setup: three questions beside the papers that the answers change."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from functools import partial
from typing import Literal, TypeAlias

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.reactive import Initialize, reactive
from textual.widgets import Button, ContentSwitcher, Label, ListItem, ListView

from ethernity.app.desk.controls import LoudButton
from ethernity.app.desk.dialogs import DeskScreen
from ethernity.app.desk.home import Claim, Explanation
from ethernity.app.desk.key_row import KeyRow
from ethernity.app.desk.picker import KeyButton
from ethernity.app.desk.pictures import (
    BlankPapers,
    Fan,
    Logo,
    Paper,
    SetupPapers,
    SetupPicture,
    SheetRow,
)
from ethernity.page_sizes import paper_size_display_name, resolve_paper_size, written_paper_size
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_facts import RECOMMENDED_RECOVERY, SheetQuorum
from ethernity.tasks.first_setup import SETUP_STEPS, SetupAnswers, SetupStep, deal_sheets
from ethernity.tasks.models import TaskIssue
from ethernity.tasks.page_plan import EXAMPLE_KB
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_story import TaskPaper, task_story

# The settings to save, or why they can't be. With "restore" nothing was answered yet.
SetupEnd: TypeAlias = SettingsTaskState | TaskIssue | Literal["restore"]

_QUESTIONS: dict[SetupStep, str] = {
    "paper": "What paper do you print on?",
    "design": "How should the pages look?",
    "sheets": "How many shards hold the key?",
}
_CHOOSE = Binding.Group("choose", compact=True)


class Choice(ListItem):
    """One answer, with a few words about it."""

    def __init__(self, answer: str, about: str) -> None:
        super().__init__()
        self.answer = answer
        self.about = about

    def compose(self) -> ComposeResult:
        yield Label(self.answer, classes="name")
        yield Label(self.about, classes="about")


class DesignChoice(ListItem):
    """A design, and how many pages the example takes in it. They are counted meanwhile."""

    pages: reactive[Mapping[str, int]] = reactive[Mapping[str, int]]({}, recompose=True)

    def __init__(self, design: str) -> None:
        super().__init__()
        self.design = design

    def compose(self) -> ComposeResult:
        count = self.pages.get(self.design)
        yield Label(self.design.title(), classes="name")
        yield Label("" if count is None else f"{count:>2} pages", classes="about")


class Choices(ListView, inherit_bindings=False):
    """The answers to one question. The one that is lit counts, so a click only looks at it."""

    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_CHOOSE),
        Binding("down", "cursor_down", "down", group=_CHOOSE),
    ]


class GoOnButton(LoudButton, can_focus=False):
    """The loud button. Enter does the same, so the keys never leave the answers."""


def _first_answers(setup: Setup) -> SetupAnswers:
    return setup.usual


class Setup(DeskScreen[SetupEnd]):
    """Three questions, asked once. It saves nothing: it closes with what there is to save.

    It starts with the ``usual`` answers. ``count_pages`` tells how many pages the example has as a
    backup, or None. It runs in a thread.
    """

    CSS_PATH = "setup.tcss"
    AUTO_FOCUS = "#paper Choices"
    BINDINGS = [
        Binding("enter", "next", "use it", key_display="enter"),
        Binding("enter", "finish", "finish", key_display="enter"),
        Binding("escape", "back", "back", key_display="esc"),
        Binding("s", "skip", "skip", show=False),
        Binding("r", "restore", "restore", show=False),
        Binding("q", "app.quit", "quit"),
    ]
    # The window is -broad and -tall when the larger edition fits, -mid when answers fit as bars.
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (200, "-broad")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (44, "-mid"), (54, "-tall")]

    step: reactive[SetupStep] = reactive[SetupStep]("paper", bindings=True)
    answers: reactive[SetupAnswers] = reactive[SetupAnswers](Initialize(_first_answers))
    pages: reactive[Mapping[str, int]] = reactive[Mapping[str, int]]({})
    picture: reactive[SetupPicture | None] = reactive(None)
    lines: reactive[tuple[str, str]] = reactive(("", ""))
    button_words: reactive[str] = reactive("")

    def __init__(
        self, usual: SetupAnswers, count_pages: Callable[[BackupTaskState], int | None]
    ) -> None:
        super().__init__()
        self.usual = usual
        self._count_pages = count_pages

    def compose(self) -> ComposeResult:
        usual = self.usual
        with Horizontal():
            with Vertical(classes="tasks"):
                yield Logo()
                with Vertical(classes="column"):
                    yield Claim()
                    with ContentSwitcher(initial="paper").data_bind(current=Setup.step):
                        papers = (
                            Choice(paper_size_display_name(size), _size_words(size))
                            for size in usual.papers
                        )
                        yield self._question("paper", papers, usual.papers.index(usual.paper))
                        designs = (
                            DesignChoice(name).data_bind(Setup.pages) for name in usual.designs
                        )
                        yield self._question("design", designs, usual.designs.index(usual.design))
                        sheets = (
                            Choice(f"{numbers.total} shards", _loss_words(numbers))
                            for numbers in usual.sheet_numbers
                        )
                        yield self._question(
                            "sheets", sheets, usual.sheet_numbers.index(usual.sheets)
                        )
                    with Horizontal(classes="go-on"):
                        yield GoOnButton().data_bind(words=Setup.button_words)
                        yield KeyButton("s", "Skip setup", "skip").add_class("only-first")
                        yield KeyButton("s", "Skip the rest", "skip").add_class("only-second")
                    # One line below the button on every question, so that nothing above it moves.
                    with Vertical(classes="below"):
                        yield KeyButton("r", "Restore a backup I have", "restore").add_class(
                            "only-first"
                        )
                        yield Label("You can change it all later in Settings.", classes="only-last")
            with Vertical(classes="papers"):
                yield SetupPapers().data_bind(Setup.picture)
                yield Explanation().data_bind(Setup.lines)
        yield KeyRow()

    def _question(self, step: SetupStep, answers: Iterable[ListItem], lit: int) -> Vertical:
        return Vertical(
            Horizontal(
                Label(_QUESTIONS[step], classes="ask"),
                Label(f"{SETUP_STEPS.index(step) + 1} of {len(SETUP_STEPS)}", classes="count"),
                classes="question",
            ),
            Choices(*answers, initial_index=lit),
            id=step,
        )

    def on_mount(self) -> None:
        for step in SETUP_STEPS:
            # Not by message: enter can follow the down key at once, and must take the new answer.
            self.watch(self._choices(step), "index", partial(self._take_answer, step), init=False)
        self.count_example()

    def _choices(self, step: SetupStep) -> Choices:
        return self.query_one(f"#{step} Choices", Choices)

    # Moving on

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        first, last = self.step == SETUP_STEPS[0], self.step == SETUP_STEPS[-1]
        works = {
            "back": not first,
            "restore": first,
            "next": not last,
            "skip": not last,
            "finish": last,
        }
        return works.get(action, True) and super().check_action(action, parameters)

    @on(Button.Pressed, "GoOnButton")
    async def go_on(self) -> None:
        await self.run_action("finish" if self.step == SETUP_STEPS[-1] else "next")

    def action_next(self) -> None:
        self.step = SETUP_STEPS[SETUP_STEPS.index(self.step) + 1]

    def action_back(self) -> None:
        self.step = SETUP_STEPS[SETUP_STEPS.index(self.step) - 1]

    def action_finish(self) -> None:
        self.dismiss(self.answers.to_save(frozenset(SETUP_STEPS)))

    def action_skip(self) -> None:
        """Leave the rest as it usually is. What was answered before this question counts."""

        answered = SETUP_STEPS[: SETUP_STEPS.index(self.step)]
        self.dismiss(self.answers.to_save(frozenset(answered)))

    def action_restore(self) -> None:
        self.dismiss("restore")

    # What is on screen

    def _take_answer(self, step: SetupStep, place: int | None) -> None:
        if place is None:
            return
        usual = self.usual
        match step:
            case "paper":
                self.answers = replace(self.answers, paper=usual.papers[place])
            case "design":
                self.answers = replace(self.answers, design=usual.designs[place])
            case "sheets":
                self.answers = replace(self.answers, sheets=usual.sheet_numbers[place])

    def watch_step(self) -> None:
        for step, name in zip(SETUP_STEPS, ("-first", "-second", "-last"), strict=True):
            self.set_class(self.step == step, name)
        if self.is_mounted:
            # At once: the next key can be there already, and is for the new question.
            self.set_focus(self._choices(self.step))
        self._show()

    def watch_answers(self, before: SetupAnswers, answers: SetupAnswers) -> None:
        if before.paper != answers.paper:
            self.count_example()
        self._show()

    def _show(self) -> None:
        answers = self.answers
        match self.step:
            case "paper":
                self.button_words = f"Use {paper_size_display_name(answers.paper)}"
                self.lines = (
                    "Every page is made for this paper.",
                    "Codes that get shrunk may not scan.",
                )
            case "design":
                self.button_words = f"Use {answers.design.title()}"
                self.lines = (
                    "Every page you print gets this design.",
                    f"The page counts are for {EXAMPLE_KB} kB of files.",
                )
            case "sheets":
                self.button_words = "Finish"
                _, what_opens_it = task_story("backup", answers.sheets).lines
                self.lines = (what_opens_it, "Keep them in different places.")
        self.lay_out(self.step, answers)

    @work(exclusive=True, group="picture", description="Read how the papers look")
    async def lay_out(self, step: SetupStep, answers: SetupAnswers) -> None:
        self.picture = await asyncio.to_thread(_picture, step, answers)

    @work(exclusive=True, group="pages", description="Count the pages of each design")
    async def count_example(self) -> None:
        """Count them for the next question. Going there does not stop it, another paper does."""

        answers, self.pages = self.answers, {}
        for design in answers.designs:
            count = await asyncio.to_thread(self._count_pages, answers.example_backup(design))
            if count is not None:
                self.pages = {**self.pages, design: count}


def _size_words(size: str) -> str:
    width, height, unit = written_paper_size(size)
    return f"{width} x {height} {unit}"


def _loss_words(numbers: SheetQuorum) -> str:
    return f"you can lose {numbers.total - numbers.required}"


def _picture(step: SetupStep, answers: SetupAnswers) -> SetupPicture:
    """Lay out the papers. This reads the files of the design."""

    def printed(paper: TaskPaper) -> Paper:
        return Paper(paper.first_page(answers.design, answers.paper), paper.name)

    match step:
        case "paper":
            paper = resolve_paper_size(answers.paper)
            width, height, unit = written_paper_size(answers.paper)
            return BlankPapers(
                name=paper.display_name,
                width=f"{width} {unit}",
                height=f"{height} {unit}",
                width_mm=paper.width_mm,
                height_mm=paper.height_mm,
            )
        case "design":
            papers = task_story("backup", RECOMMENDED_RECOVERY).papers
            return Fan("backup", tuple(map(printed, papers)))
        case "sheets":
            dealt = deal_sheets(answers.sheets)
            return SheetRow(printed(dealt.backup), tuple(map(printed, dealt.sheets)), dealt.needed)


__all__ = ["Setup", "SetupEnd"]
