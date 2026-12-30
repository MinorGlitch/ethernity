"""The last look before a task writes files, and the run itself. Every task uses this screen."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from time import monotonic
from typing import Literal, Protocol, Self

from rich.cells import cell_len, chop_cells
from textual import on, work
from textual.app import ComposeResult, RenderResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.geometry import Size
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Digits, Label, ListItem, ListView, Static

from ethernity.app.desk.execution.endings import (
    ACTS_OF_THE_RUN_SCREEN,
    RunStory,
    StepState,
    StoryAct,
    StoryButton,
    StoryStep,
    StoryText,
)
from ethernity.app.desk.execution.job import RunJob, run_to_ending
from ethernity.app.desk.execution.outcome import (
    EndingKind,
    RunEnding,
    RunResult,
    ended_well,
    key_test_failed,
)
from ethernity.app.desk.execution.progress import PdfPages, RunProgress
from ethernity.app.desk.execution.recovery_check_requests import generated_recovery_request
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.home import TASK_NAMES
from ethernity.app.desk.pictures.files import FilesFacts, FilesPicture, FilesState
from ethernity.app.desk.pictures.page import Document
from ethernity.app.desk.pictures.press import PdfPlaces, Press, TestFacts
from ethernity.app.desk.pictures.wall import PageWall, PaperState, Pile
from ethernity.app.desk.printing.drawing import DrawPage
from ethernity.app.desk.printing.page_plan import DocumentPages, document_rows
from ethernity.app.desk.screens.check_dialog import CheckDialog, CheckPapers
from ethernity.app.desk.shown_text import shown_text
from ethernity.app.desk.task_types import TaskKey
from ethernity.app.desk.widgets.controls import (
    DocumentList,
    LoudButton,
    Overflow,
    PageProgress,
    Scroller,
    words_label,
)
from ethernity.app.desk.widgets.dialogs import DeskScreen, ErrorDetail, Masthead
from ethernity.app.desk.widgets.key_row import KeyRow
from ethernity.app.desk.widgets.picker import FolderLine
from ethernity.app.output_paths import open_documents, open_folder
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.add_files.service import AddFilesExecutionResult
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_summary import format_count

# "left": the user went back, and the screen is about to close. Nothing starts from then on.
Mode = Literal["look", "running", "stopping", "ended", "left"]
Look = Literal["looking", "ready", "refused"]

_CHOOSE = Binding.Group("choose", compact=True)

# So many seconds the button that starts the run is on screen before it takes a press.
_TIME_TO_SEE = 0.25

# With more PDFs than this, one bar stands for all of them.
_BLOCKS = 12

# The words below a pile, and those for a narrow one.
_LABELS: dict[DocumentKind, tuple[str, str]] = {
    "backup": ("Backup", "Backup"),
    "guide": ("Recovery guide", "Guide"),
    "inventory": ("Inventory", "Inventory"),
    "sheet": ("Shard", "Shard"),
    "signing_sheet": ("Signing-key shard", "Key"),
    "kit": ("Recovery kit", "Kit"),
}
_SIGNS: dict[StepState, str] = {"done": "✓", "running": "◆", "waiting": "◇", "failed": "×"}

# How an ending looks. What it says and offers is in its story.
Tone = Literal["good", "careful", "partly", "stopped", "bad"]
_TONES: dict[EndingKind, Tone] = {
    "done": "good",
    "done_with_notes": "good",
    "done_uncounted": "good",
    "stopped": "stopped",
    "saved_not_found": "bad",
}
_TONE_SIGNS: dict[Tone, str] = {
    "good": "✓",
    "careful": "!",
    "partly": "!",
    "stopped": "■",
    "bad": "×",
}

# The keys of the next steps, each with its words. The key stands beside its step.
_STEP_KEYS: dict[StoryAct, tuple[str, str]] = {
    "open_pdfs": ("o", "open the PDFs"),
    "test_pdfs": ("t", "test a printed page"),
    "copy_fingerprint": ("y", "copy the fingerprint"),
}


class Runs(Protocol):
    """Who allows one run at a time. This is the app."""

    def begin_run(self) -> ExecutionControl | None: ...

    def end_run(self, result: RunResult | None) -> None: ...

    def request_cancel(self) -> bool: ...


class StoryPart(Vertical):
    """A part of the panel. It draws a part of the story, and is not there when that is empty."""

    story: reactive[RunStory] = reactive(RunStory(title="", sentence=""), recompose=True)


class Heading(StoryPart):
    """What this is about. After the run it has a sign, and says when there are notes below."""

    ending: reactive[RunEnding | None] = reactive(None, recompose=True)

    def __init__(self, reserved: tuple[StoryText, ...] | None) -> None:
        super().__init__()
        self._reserved = reserved

    def compose(self) -> ComposeResult:
        with Horizontal():
            if self.ending is not None:
                yield Label(_TONE_SIGNS[_tone(self.ending)], classes="sign")
            with Vertical():
                yield words_label(self.story.title, "title")
                yield words_label(self.story.sentence, "sentence")
                if self.ending is not None:
                    notes = self.story.notes
                    if self._reserved is not None:
                        notes = tuple(note for note in notes if note in self._reserved)
                    if notes:
                        above = "files" if self._reserved is not None else "pages"
                        known = format_count(len(notes), "thing")
                        yield words_label(f"{known} to know, below the {above}", "notes")


class Reason(StoryPart):
    """Why it failed, and what helps."""

    def compose(self) -> ComposeResult:
        if (reason := self.story.reason) is not None:
            yield words_label(reason.text, "what")
            if reason.detail:
                yield words_label(reason.detail, "detail")


class Outcomes(StoryPart):
    """What comes out of the run. A number alone is large. One with a state has its sign."""

    def compose(self) -> ComposeResult:
        for outcome in self.story.outcomes:
            counted = outcome.text.isdecimal()
            look = f" -{outcome.state}" if outcome.state else " -counted" if counted else ""
            with Horizontal(classes=f"outcome{look}"):
                if outcome.state:
                    yield Label(_SIGNS[outcome.state], classes="sign")
                    yield words_label(outcome.text, "text")
                elif counted:
                    yield Digits(outcome.text)
                else:
                    yield words_label(outcome.text, "text")
                yield words_label(outcome.detail, "detail")


class Steps(StoryPart):
    """The stages of the run."""

    def compose(self) -> ComposeResult:
        for step in self.story.steps:
            if step.state is None:
                continue
            with Horizontal(classes=f"step -{step.state}"):
                yield Label(_SIGNS[step.state], classes="sign")
                yield words_label(step.text, "text")
            if step.detail:
                yield words_label(step.detail, "detail")


class PathLines(Static):
    """A path, over as many lines as it needs."""

    def __init__(self, path: str, classes: str) -> None:
        super().__init__(classes=classes)
        self._path = shown_text(path)

    def render(self) -> Content:
        return Content("\n".join(_broken(self._path, self.content_size.width)))

    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return len(_broken(self._path, width))


def _broken(path: str, width: int) -> list[str]:
    """Break a path between two names, or else after a "-". A name is only cut when it has neither.

    A backslash is between two names too, whatever the system: Windows writes its paths with it.
    """

    lines: list[str] = []
    while cell_len(path) > width > 1:
        fits = chop_cells(path, width)[0]
        # The first letter is left out: a "/" does not stand on a line by itself.
        between = max(fits.rfind("/", 1), fits.rfind("\\", 1))
        cut = next((at + 1 for at in (between, fits.rfind("-", 1)) if at > 0), len(fits))
        lines.append(path[:cut])
        path = path[cut:]
    return [*lines, path]


class SavedIn(StoryPart):
    """The folder or the file that the result goes to."""

    def compose(self) -> ComposeResult:
        if self.story.place_words is not None:
            around, name = self.story.place_words
            yield PathLines(around, "parent")
            yield PathLines(name, "name")


class Notes(Vertical):
    """Keep the original space below restored files so the animation never jumps."""

    warnings: reactive[tuple[str, ...]] = reactive((), recompose=True)
    ending: reactive[RunEnding | None] = reactive(None, recompose=True)

    def __init__(self, initial: tuple[StoryText, ...] | None, *, classes: str = "") -> None:
        super().__init__(classes=classes)
        self.initial = initial

    def compose(self) -> ComposeResult:
        final = self.ending.story.notes if self.ending else ()
        if self.initial is None:
            notes = final
        elif self.has_class("beside"):
            notes = tuple(note for note in final if note not in self.initial)
        else:
            notes = self.initial
        for note in (*notes, *map(StoryText, self.warnings)):
            hidden = self.ending is not None and note not in final
            with Horizontal(classes="note -over" if hidden else "note"):
                yield Label("!", classes="sign")
                with Vertical():
                    yield words_label(note.text, "text")
                    if note.detail:
                        yield words_label(note.detail, "detail")


class Hint(Static):
    story: reactive[RunStory] = reactive(RunStory(title="", sentence=""))

    def render(self) -> Content:
        return Content("\n").join(map(_hint_line, self.story.hint.splitlines()))


def _hint_line(line: str) -> Content:
    words = shown_text(line)
    key, _, rest = words.partition(" ")
    if key not in ("esc", "e"):
        return Content(words)
    return Content.from_markup("[bold $foreground]$key[/] $rest", key=key, rest=rest)


class Answer(LoudButton, inherit_bindings=False):
    """One of the buttons. The one with the focus is the loud one.

    The one that starts the run comes on by itself. A press that was meant for what was there
    before does nothing: nobody can have seen the button yet.
    """

    BINDINGS = [
        Binding("up", "screen.next_answer(-1)", "up", group=_CHOOSE),
        Binding("down", "screen.next_answer(1)", "down", group=_CHOOSE),
        Binding("enter", "press", "go", key_display="enter"),
    ]

    def __init__(
        self,
        button: StoryButton,
        *,
        first: bool,
        risky: bool,
        disabled: bool,
        clock: Callable[[], float],
    ) -> None:
        super().__init__(button.label, classes="-risky" if risky else None, disabled=disabled)
        self.act: StoryAct = button.act
        self._first = first
        self._clock = clock
        self._on_since: float | None = None

    def on_mount(self) -> None:
        if self._first:
            self.focus()

    def render(self) -> RenderResult:
        if self._on_since is None and self.act == "create" and not self.disabled:
            self._on_since = self._clock()
        return super().render()

    def press(self) -> Self:
        """Enter and a click both come here."""

        return self if self._comes_too_early() else super().press()

    def _comes_too_early(self) -> bool:
        if self.act != "create":
            return False
        return self._on_since is None or self._clock() - self._on_since < _TIME_TO_SEE


class Answers(StoryPart):
    """The buttons of the story. The one that starts the run is off until the snapshot is there."""

    look: reactive[Look] = reactive("looking", recompose=True)
    mode: reactive[Mode] = reactive("look", recompose=True)

    def __init__(self, clock: Callable[[], float]) -> None:
        super().__init__()
        self._clock = clock

    def compose(self) -> ComposeResult:
        if self.mode not in ("look", "ended"):
            return
        ready = self.look == "ready"
        first = self.story.first_button if ready else "go_back"
        for button in self.story.buttons:
            starts = button.act == "create"
            yield Answer(
                button,
                first=self.look != "looking" and button.act == first,
                risky=starts and self.story.risky,
                disabled=starts and not ready,
                clock=self._clock,
            )


class NextStep(ListItem):
    """Something to do with the result. It gets a tick once that has happened."""

    done: reactive[bool] = reactive(False, recompose=True)

    def __init__(self, step: StoryStep) -> None:
        super().__init__(disabled=step.act is None)
        self.step = step

    def compose(self) -> ComposeResult:
        step = self.step
        # What the app can't do has no box, because it never gets a tick.
        with Horizontal():
            yield Label("■" if step.act is None else "✓" if self.done else "□", classes="sign")
            yield words_label(step.text, "text")
            if step.act in _STEP_KEYS:
                key, _ = _STEP_KEYS[step.act]
                yield Label(key, classes="key")
        if step.detail:
            yield words_label(step.detail, "detail")

    def watch_done(self, done: bool) -> None:
        self.set_class(done, "-done")


class StepList(ListView, Scroller, inherit_bindings=False):
    BINDINGS = [
        Binding("up", "cursor_up", "up", group=_CHOOSE),
        Binding("down", "cursor_down", "down", group=_CHOOSE),
        Binding("enter", "select_cursor", "go", key_display="enter"),
    ]


class NextSteps(StoryPart):
    """What to do with the result: the steps of the story that are not stages of the run."""

    ticked: reactive[frozenset[StoryAct]] = reactive(frozenset[StoryAct]())

    def compose(self) -> ComposeResult:
        steps = [NextStep(step) for step in self.story.steps if step.state is None]
        if steps:
            yield StepList(*steps)

    def watch_ticked(self) -> None:
        for item in self.query(NextStep):
            item.done = item.step.act in self.ticked


class Fingerprint(StoryPart):
    def compose(self) -> ComposeResult:
        if self.story.fingerprint:
            yield Label("Fingerprint", classes="head")
            yield words_label(" ".join(self.story.fingerprint), "groups")


class Blocks(Horizontal):
    """How far the run is: a block for each PDF, or one bar."""

    progress: reactive[RunProgress] = reactive(RunProgress())

    async def watch_progress(self, before: RunProgress, progress: RunProgress) -> None:
        only_checked = progress == replace(before, checked=progress.checked)
        if before.checked and progress.checked and only_checked:
            # One more page was read back. Only the bar of this PDF grows.
            for bar in self.query(".-pages").results(PageProgress):
                bar.progress = progress.checked
        elif self.is_attached:
            await self.recompose()

    def compose(self) -> ComposeResult:
        progress = self.progress
        done, pdfs = len(progress.finished), progress.pdfs or 0
        if progress.files_total:
            yield _bar(progress.files_done, progress.files_total)
        elif not done and progress.document is None and not progress.stopping:
            yield PageProgress()
        elif pdfs > _BLOCKS:
            yield _bar(done, pdfs)
        else:
            for number in range(max(pdfs, done)):
                if number == done and progress.document is not None and not progress.stopping:
                    yield _checking_bar(progress)
                else:
                    yield _bar(int(number < done), 1)


def _checking_bar(progress: RunProgress) -> PageProgress:
    """The bar of the PDF that is made now. It fills with the pages that were read back."""

    if not (progress.checked and progress.pages):
        return PageProgress()
    bar = _bar(progress.checked, progress.pages)
    bar.add_class("-pages")
    return bar


def _bar(done: int, total: int) -> PageProgress:
    bar = PageProgress(total)
    bar.progress = done
    return bar


class Documents(DocumentList, can_focus=False):
    """The PDFs that will be made, only to read."""


class StoryPanel(Vertical):
    """The panel that tells the story."""


# Cancelling a review returns None. A completed run returns its ending with the next
# action, or with no action when the user chose to go home.
RunAnswer = tuple[RunEnding, StoryAct | None]


class RunScreen(DeskScreen[RunAnswer | None]):
    """The last look at a task, its run, and how that ended.

    It opens at once and takes the snapshot that runs: what changes later has no part in it. The
    button that starts is off until then. ``mode`` says where the run is. The screen stays until the
    thread of the run has ended. Dismissal returns the ending and the action the task should take,
    or None when nothing ran.

    ``clock`` tells the seconds for the button that starts, which takes no press right away.
    """

    # The button that comes first takes the focus itself, once it can be pressed.
    AUTO_FOCUS = ""
    HORIZONTAL_BREAKPOINTS = [(0, "-usual"), (150, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-low"), (36, "-high")]
    BINDINGS = [
        Binding("f", "do('open_folder')", "open the folder"),
        *(
            Binding(key, f"do('{act}')", words, show=False)
            for act, (key, words) in _STEP_KEYS.items()
        ),
        Binding("e", "show_error", "show the error"),
        Binding("pagedown", "read_on(1)", "read on", key_display="pgdn"),
        Binding("pageup", "read_on(-1)", "read back", key_display="pgup"),
        Binding("escape", "back", "back", key_display="esc"),
        Binding("escape", "stop", "stop", key_display="esc"),
        Binding("escape", "close", "home", key_display="esc"),
        Binding("question_mark", "help", "help", key_display="?"),
    ]

    class HelpAsked(Message):
        """The user wants the help."""

    class Progressed(Message):
        """The run is further. It comes from the thread of the run, and the app sees it too.

        A report holds the whole state, so one that waits is left out when the next is there.
        """

        def __init__(self, progress: RunProgress) -> None:
            super().__init__()
            self.progress = progress

        def can_replace(self, message: Message) -> bool:
            return isinstance(message, RunScreen.Progressed)

    class Ended(Message):
        """The run has ended and has cleaned up. Nothing of it is still at work."""

        def __init__(self, task: TaskKey, ending: RunEnding) -> None:
            super().__init__()
            self.task = task
            self.ending = ending

    class Tried(Message):
        """The system was asked to open something. ``worked`` is False when it could not."""

        def __init__(self, act: StoryAct, *, worked: bool) -> None:
            super().__init__()
            self.act = act
            self.worked = worked

    mode: reactive[Mode] = reactive("look", bindings=True)
    look: reactive[Look] = reactive("looking")
    refusal: reactive[str] = reactive("")
    warnings: reactive[tuple[str, ...]] = reactive(())
    progress: reactive[RunProgress] = reactive(
        RunProgress(), bindings=True, init=False, always_update=True
    )
    ending: reactive[RunEnding | None] = reactive(None)
    story: reactive[RunStory] = reactive(RunStory(title="", sentence=""))
    ticked: reactive[frozenset[StoryAct]] = reactive(frozenset[StoryAct]())

    def __init__(self, job: RunJob, runs: Runs, *, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        # The panel handed off its own request. ReviewedTask captures it with the settings.
        self.job = job
        self.set_reactive(RunScreen.story, job.stories.confirm())
        self.set_class(job.restored is not None, "-files")
        self._runs = runs
        self._clock = clock
        self._reviewed: ReviewedTask | None = None
        # What the system is opening now. A second key does not open it twice.
        self._opening: set[StoryAct] = set()
        self._facts = Overflow(classes="facts")
        self._drawn: dict[_Place, Document] = {}
        self._tested: tuple[tuple[str, int], ...] = ()
        # The opened backup of this run was shown long enough.
        self._was_read = False

    def compose(self) -> ComposeResult:
        restoring = self.job.restored is not None
        reserved = self.story.notes if restoring else None
        yield Masthead(shown_text(self.job.here) or TASK_NAMES[self.job.task])
        where = FolderLine(classes="where")
        where.folder = self.job.folder
        yield where
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                if restoring:
                    self._files = FilesPicture(self._clock)
                    yield self._files
                else:
                    self._wall = PageWall()
                    self._press = Press(self._clock)
                    with Overflow(classes="pages"):
                        yield self._wall
                    yield self._press
                yield Notes(reserved, classes="below").data_bind(RunScreen.ending)
            with StoryPanel(classes="panel"):
                yield Heading(reserved).data_bind(RunScreen.story, RunScreen.ending)
                with self._facts:
                    yield Reason().data_bind(RunScreen.story)
                    if not restoring:
                        documents = Documents()
                        documents.documents = tuple(
                            replace(row, name=self.job.names.get(row.kind, row.name))
                            for row in document_rows(self.job.plan)
                        )
                        yield documents
                    yield Outcomes().data_bind(RunScreen.story)
                    yield Blocks().data_bind(RunScreen.progress)
                    yield Steps().data_bind(RunScreen.story)
                    yield SavedIn().data_bind(RunScreen.story)
                    yield Notes(self.story.notes).data_bind(RunScreen.warnings)
                    if reserved is not None:
                        yield Notes(reserved, classes="beside").data_bind(RunScreen.ending)
                    yield RunRefusal().data_bind(RunScreen.refusal)
                yield Hint().data_bind(RunScreen.story)
                yield Answers(self._clock).data_bind(
                    RunScreen.story, RunScreen.look, RunScreen.mode
                )
                yield NextSteps().data_bind(RunScreen.story, RunScreen.ticked)
                yield Fingerprint().data_bind(RunScreen.story)
        yield KeyRow()

    def on_mount(self) -> None:
        self._show_picture()
        self.take_snapshot()

    # The last look

    @work(group="snapshot", description="Take the task as it is now")
    async def take_snapshot(self) -> None:
        try:
            reviewed = await asyncio.to_thread(ReviewedTask.capture, self.job.state)
        except (OSError, RuntimeError, ValueError):
            # The error can hold what was typed, so nobody gets to see it.
            self.refusal = "The settings or a file can't be read. Go back and try again."
            self.look = "refused"
            return
        issues = [issue for issue in reviewed.issues if issue.code not in self.job.told]
        self.warnings = _messages(issue.message for issue in issues if issue.severity == "warning")
        self.refusal = "\n".join(
            _messages(issue.message for issue in issues if issue.severity == "error")
        )
        if self.refusal:
            self.look = "refused"
        else:
            self._reviewed = reviewed
            self.look = "ready"

    @on(Button.Pressed)
    def do_what_it_says(self, event: Button.Pressed) -> None:
        event.stop()
        if not isinstance(event.button, Answer):
            return
        if self.mode == "ended":
            self.action_do(event.button.act)
        elif self.mode == "look":
            if event.button.act == "create":
                self._start()
            else:
                self.action_back()

    def action_next_answer(self, step: int) -> None:
        if step > 0:
            self.focus_next(Answer)
        else:
            self.focus_previous(Answer)

    def action_read_on(self, step: int) -> None:
        """Move what does not fit in the panel, while a button keeps the focus.

        Down it goes first through what is above the button, then through the next steps.
        """

        if (part := self._part_to_read(up=step < 0)) is None:
            return
        if step < 0:
            part.scroll_page_up()
        else:
            part.scroll_page_down()

    def _part_to_read(self, *, up: bool) -> Scroller | None:
        parts = (self._facts, *self.query(StepList))
        if up:
            return next((part for part in reversed(parts) if part.above), None)
        return next((part for part in parts if part.below), None)

    def action_help(self) -> None:
        self.post_message(self.HelpAsked())

    def action_back(self) -> None:
        self._leave("go_back")

    def _leave(self, act: StoryAct | None) -> None:
        # A press of the button that starts can be on its way here, and must find the look over.
        self.mode = "left"
        self.dismiss((self.ending, act) if self.ending is not None else None)

    # The run

    def _start(self) -> None:
        if self._reviewed is None:
            return
        control = self._runs.begin_run()
        if control is None:
            return
        # Nothing of an earlier run stays.
        self.ending = None
        self.ticked = frozenset()
        self._was_read = False
        self.mode = "running"
        self._tested = ()
        self.progress = RunProgress()
        if self.job.tested is not None:
            self.list_tested(self.job.tested)
        self._run_in_thread(self._reviewed, control)

    @work(thread=True, group="run", description="Make the files of the task")
    def _run_in_thread(self, reviewed: ReviewedTask, control: ExecutionControl) -> None:
        ending = run_to_ending(self.job, reviewed, control, self._publish, clock=self._clock)
        self.post_message(self.Ended(self.job.task, ending))

    def _publish(self, progress: RunProgress) -> None:
        self.post_message(self.Progressed(progress))

    @on(Progressed)
    def show_report(self, message: Progressed) -> None:
        # A report can be on its way while the user stops the run.
        progress = message.progress
        self.progress = progress.as_stopping() if self.mode == "stopping" else progress

    def action_stop(self) -> None:
        if self._runs.request_cancel():
            self.mode = "stopping"
            self.progress = self.progress.as_stopping()
        else:
            # Saving began a moment ago, and the report of it is on its way.
            self.progress = replace(self.progress, can_stop=False)

    @on(Ended)
    def show_ending(self, message: Ended) -> None:
        self.ending = message.ending
        self.story = message.ending.story
        self.mode = "ended"
        self._show_picture()
        # The app may close now, so this comes last.
        self._runs.end_run(message.ending.result)

    # The result

    @on(ListView.Selected)
    def do_next_step(self, event: ListView.Selected) -> None:
        if isinstance(event.item, NextStep) and event.item.step.act is not None:
            self.action_do(event.item.step.act)

    def action_do(self, act: StoryAct) -> None:
        """Do what the ending offers. A press can come late, when something else is on top."""

        ending = self.ending
        if ending is None or not self.is_active or not self._offers(act):
            return
        if act in ("try_again", "start_again"):
            self._start()
        elif act not in ACTS_OF_THE_RUN_SCREEN:
            self._leave(act)
        elif act == "copy_fingerprint":
            self.app.copy_to_clipboard("".join(ending.story.fingerprint))
            # Whether the terminal took it is not known.
            self.notify("Sent to the clipboard. Not every terminal takes it.")
            self._tick(act)
        elif act == "open_folder" and (folder := ending.story.folder_to_open) is not None:
            self._open(act, "The folder", partial(open_folder, folder))
        elif act == "open_pdfs" and ending.result is not None:
            self._open(act, "The PDFs", partial(open_documents, ending.result.output_paths))
        elif (
            act == "test_pdfs"
            and isinstance(ending.result, (BackupResult, AddFilesExecutionResult))
            and self._reviewed is not None
        ):
            request = partial(generated_recovery_request, self._reviewed, ending.result)
            papers = self._papers_to_test(ending)
            dialog = CheckDialog(request, papers, clock=self._clock)
            self.app.push_screen(dialog, self._note_test)

    def _papers_to_test(self, ending: RunEnding) -> CheckPapers | None:
        """The papers that the test of this result takes: what was saved, and what opens it."""

        made = self.progress.finished
        backup = next((paper for paper in made if paper.kind == "backup"), None)
        if backup is None or self.job.draw is None:
            return None
        pile_of = partial(_checked_pile, self.job.draw, self.job.names)
        sheets = tuple(paper for paper in made if paper.kind == "sheet")
        if sheets and not _lacks_its_sheets(ending):
            return CheckPapers(self.job.draw, pile_of, backup, sheets, self.job.needed)
        if (older := self.job.older_sheets) is None:
            return CheckPapers(self.job.draw, pile_of, backup)
        sheets = tuple(
            DocumentPages(kind="sheet", pages=1, number=number, total=older.total)
            for number in older.loaded
        )
        return CheckPapers(self.job.draw, pile_of, backup, sheets, older.needed)

    def action_close(self) -> None:
        self._leave(None)

    def action_show_error(self) -> None:
        if self.ending is not None and self.ending.detail is not None:
            self.app.push_screen(ErrorDetail(self.ending.detail))

    def _tick(self, act: StoryAct) -> None:
        self.ticked = self.ticked.union((act,))

    def _note_test(self, passed: bool | None) -> None:
        if passed:
            self._tick("test_pdfs")

    def _open(self, act: StoryAct, what: str, start: Callable[[], None]) -> None:
        if act not in self._opening:
            self._opening.add(act)
            self._open_in_thread(act, what, start)

    @work(thread=True, group="open", description="Open what the task made")
    def _open_in_thread(self, act: StoryAct, what: str, start: Callable[[], None]) -> None:
        """The thread goes on when this screen closes, so the app is told what went wrong."""

        app = self.app
        try:
            start()
        except OSError as error:
            words = shown_text(f"{what} can't be opened: {error}")
            app.notify(words, severity="error", markup=False)
            self.post_message(self.Tried(act, worked=False))
        else:
            self.post_message(self.Tried(act, worked=True))

    @on(Tried)
    def note_opened(self, message: Tried) -> None:
        self._opening.discard(message.act)
        if message.worked:
            self._tick(message.act)

    def _offers(self, act: object) -> bool:
        """Whether the ending on screen has this. A folder can always be opened with its key."""

        if self.mode != "ended":
            return False
        has_folder = self.story.folder is not None
        return (act == "open_folder" and has_folder) or act in self.story.offered

    def _leads_back(self) -> bool:
        """Whether escape goes to the choices of the task, and not home."""

        return self.ending is None or not self.ending.task_is_over

    # What is on screen

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        at_rest = self.mode in ("look", "ended")
        if action in ("back", "close", "help") and not at_rest:
            return False
        if action in ("back", "close") and (action == "back") != self._leads_back():
            return False
        if action == "do" and not self._offers(*parameters):
            return False
        if action == "show_error" and (self.ending is None or self.ending.detail is None):
            return False
        if action == "read_on" and self._part_to_read(up=parameters == (-1,)) is None:
            return False
        if action == "next_answer" and len(self.story.buttons) < 2:
            return False
        if action == "stop" and not (self.mode == "running" and self.progress.can_stop):
            return False
        return super().check_action(action, parameters)

    def watch_mode(self, before: Mode, mode: Mode) -> None:
        self.remove_class(f"-{before}")
        self.add_class(f"-{mode}")

    def watch_ending(self, ending: RunEnding | None) -> None:
        now = None if ending is None else _tone(ending)
        for tone in _TONE_SIGNS:
            self.set_class(tone == now, f"-{tone}")
        self.set_class(ending is not None and ending.saved != "nothing", "-kept")
        self.set_class(ending is not None and bool(ending.story.notes), "-noted")

    def watch_story(self) -> None:
        self.set_class(any(step.state is None for step in self.story.steps), "-next")
        self.set_class(bool(self.story.hint), "-hint")

    def watch_progress(self) -> None:
        self.story = self.job.stories.running(self.progress)
        self._show_picture()

    @on(Press.Through)
    def show_piles_again(self) -> None:
        # One that an earlier run has sent can arrive when the next run has already started.
        if self._press.test.backup_is_open:
            self._was_read = True
            self._show_picture()

    def _show_picture(self) -> None:
        if (files := self.job.restored) is not None:
            state = self._files_state()
            done = len(files) if state == "saved" else self.progress.files_done
            self._files.facts = FilesFacts(files, done, state)
            return

        stopped = self.ending is not None and self.ending.kind == "stopped"
        papers = self.progress.papers(self.job.plan, stopped=stopped)
        piles: list[Pile] = []
        made: dict[_Place, Pile] = {}
        places: list[PdfPlaces] = []
        missing: list[DocumentPages] = []
        for index, (pdf, state) in enumerate(self._paper_states(papers.ordered)):
            document = pdf.document
            place = _place(document)
            if place not in self._drawn:
                missing.append(document)
                continue
            pile = _pile(self._drawn[place], document, state, self.job.names.get(document.kind, ""))
            piles.append(pile)
            if self.progress.testing and index < len(self.progress.finished):
                made[place] = pile
            if papers.follows_plan:
                if self.progress.stopping and pdf.checked:
                    # Even a partially read PDF gives up the pages that passed the check.
                    pile = replace(pile, state="given up")
                places.append(PdfPlaces(pile, pdf.drawn, pdf.checked))

        self._wall.planned = self.mode == "look" and not self.job.plan.exact
        self._wall.piles = tuple(piles)
        self._press.pdfs = () if missing else tuple(places)
        self._press.test = self._test(made)
        self._press.testing = self._press.test.backup is not None
        self.set_class(self._is_pressing(), "-pressing")
        if missing and self.job.draw is not None:
            self.draw_documents(self.job.draw, missing)

    def _files_state(self) -> FilesState:
        """What is known about the files that are restored. One that may be gone has no tick."""

        if self.ending is None:
            running: FilesState = "given up" if self.progress.stopping else "running"
            return "waiting" if self.mode == "look" else running
        if ended_well(self.ending):
            return "saved"
        gone = self.ending.saved == "nothing" or self.ending.kind == "saved_not_found"
        return "given up" if gone else "ready"

    def _is_pressing(self) -> bool:
        if self.mode == "look" or self._was_read:
            return False
        press = self._press
        if self.ending is not None:
            # A test that failed stays to be looked at. One that passed stays until it was read,
            # but an opened backup beside words that nothing was saved would look like a saved one.
            is_good = press.test.backup_is_open and ended_well(self.ending)
            return press.testing and (press.test.failed or is_good)
        return press.testing or bool(press.pdfs)

    def _test(self, made: Mapping[_Place, Pile]) -> TestFacts:
        """How far the test of the key is. Empty before it, and until its papers can be shown.

        The papers are those that the run has made: a plan can name other sheets, or none.
        """

        progress, ending = self.progress, self.ending
        backup = made.get(("backup", None))
        sheets = [paper for paper in progress.finished if paper.kind == "sheet"]
        # Without its sheets the picture would say that the passphrase itself is tested.
        lacks_sheets = self.job.needed > 0 and not sheets
        if backup is None or lacks_sheets:
            return TestFacts()
        if any(_place(sheet) not in made for sheet in sheets):
            return TestFacts()
        return TestFacts(
            backup=backup,
            sheets=tuple(made[_place(sheet)] for sheet in sheets),
            parts=progress.test.parts(len(sheets), self.job.needed),
            key_is_back=progress.test.key_is_back,
            backup_is_open=progress.test.backup_is_open,
            failed=ending is not None and key_test_failed(ending, progress),
            files=(self._tested or progress.loaded) if progress.test.backup_is_open else (),
        )

    def _paper_states(self, papers: tuple[PdfPages, ...]) -> Iterable[tuple[PdfPages, PaperState]]:
        """Choose each pile's appearance once, including what was actually saved."""

        progress, ending = self.progress, self.ending
        if self.mode == "look":
            yield from ((pdf, "inked") for pdf in papers)
            return

        made: PaperState = "given up" if progress.stopping else "checked"
        finished = papers[: len(progress.finished)]
        if ending is not None:
            made = _saved_paper_state(ending)
            if self.job.new_sheets and _lacks_its_sheets(ending):
                # New sheets are saved together or not at all, even if some were checked.
                yield from ((pdf, made) for pdf in finished if pdf.document.kind != "sheet")
                for sheet in self.job.plan.documents:
                    if sheet.kind == "sheet":
                        yield PdfPages(sheet), "failed"
                return
        yield from ((pdf, made) for pdf in finished)
        waiting = papers[len(finished) :]
        if progress.document is not None and (ending is None or ending.kind != "stopped"):
            if ending is not None:
                yield waiting[0], "failed"
            elif progress.stopping:
                yield waiting[0], "empty"
            else:
                drawn = progress.pages is not None and progress.page >= progress.pages
                yield waiting[0], "checking" if drawn else "preparing"
            waiting = waiting[1:]
        yield from ((pdf, "unmade" if ending is not None else "empty") for pdf in waiting)

    @work(group="papers", exclusive=True, description="Read how the pages look")
    async def draw_documents(self, draw: DrawPage, documents: list[DocumentPages]) -> None:
        def draw_all() -> dict[tuple[DocumentKind, int | None], Document]:
            return {(document.kind, document.number): draw(document) for document in documents}

        self._drawn.update(await asyncio.to_thread(draw_all))
        self._show_picture()

    @work(group="tested", exclusive=True, description="List the files that go into the backup")
    async def list_tested(self, tested: Callable[[], Sequence[tuple[str, int]]]) -> None:
        self._tested = tuple(await asyncio.to_thread(tested))
        self._show_picture()


class RunRefusal(Static):
    """Why the run can't start."""

    refusal: reactive[str] = reactive("", layout=True)

    def render(self) -> Content:
        return Content("\n".join(map(shown_text, self.refusal.splitlines())))


def _tone(ending: RunEnding) -> Tone:
    tone = _TONES.get(ending.kind, "bad" if ending.saved == "nothing" else "partly")
    return "careful" if tone == "good" and ending.story.careful else tone


def _saved_paper_state(ending: RunEnding) -> PaperState:
    """A PDF that might be gone gets no tick."""
    if ending.saved == "nothing":
        return "unsaved"
    missing = (
        ending.kind == "partly_done" and ending.result is not None and not _lacks_its_sheets(ending)
    )
    return "inked" if ending.saved == "unknown" or missing else "checked"


def _lacks_its_sheets(ending: RunEnding) -> bool:
    """Whether the backup is saved, but none of the sheets that were to go with it."""

    return isinstance(ending.result, AddFilesExecutionResult) and ending.result.partial


def _messages(messages: Iterable[str]) -> tuple[str, ...]:
    """Each message once, in order."""
    return tuple(dict.fromkeys(messages))


_Place = tuple[DocumentKind, int | None]


def _place(document: DocumentPages) -> _Place:
    return document.kind, document.number


def _pile(drawn: Document, document: DocumentPages, state: PaperState, name: str) -> Pile:
    """The paper of a PDF. ``name`` is what the task calls it, or empty when that is the usual."""

    label, short_label = (name, name.split()[0]) if name else _LABELS[document.kind]
    number = "" if document.number is None else f" {document.number}"
    return Pile(
        document=replace(drawn, pages=document.pages),
        label=f"{label}{number}",
        short_label=f"{short_label}{number}",
        state=state,
    )


def _checked_pile(
    draw: DrawPage, names: Mapping[DocumentKind, str], document: DocumentPages
) -> Pile:
    return _pile(draw(document), document, "checked", names.get(document.kind, ""))


__all__ = ["RunAnswer", "RunScreen", "Runs"]
