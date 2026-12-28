"""The last look before a task writes files, and the run itself. Every task uses this screen."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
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

from ethernity.app.desk.attempt import Attempt
from ethernity.app.desk.check_dialog import CheckDialog, CheckPapers
from ethernity.app.desk.controls import (
    DocumentList,
    LoudButton,
    Overflow,
    PageProgress,
    Scroller,
    words_label,
)
from ethernity.app.desk.dialogs import DeskScreen, ErrorDetail, Masthead
from ethernity.app.desk.drawing import DrawPage
from ethernity.app.desk.files_picture import FilesFacts, FilesPicture, FilesState
from ethernity.app.desk.home import TASK_NAMES
from ethernity.app.desk.key_row import KeyRow
from ethernity.app.desk.picker import FolderLine
from ethernity.app.desk.pictures import Document, PageWall, PaperState, Pile
from ethernity.app.desk.press import PdfPlaces, Press, TestedFile, TestFacts
from ethernity.app.output_paths import open_documents, open_folder
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.tasks.endings import (
    ACTS_OF_THE_RUN_SCREEN,
    RunStory,
    StepState,
    StoryAct,
    StoryButton,
    StoryStep,
    StoryText,
)
from ethernity.tasks.file_summary import format_count
from ethernity.tasks.models import DocumentKind, TaskExecutionResult
from ethernity.tasks.page_plan import DocumentPages, PagePlan, document_rows
from ethernity.tasks.recovery_check_requests import generated_recovery_request
from ethernity.tasks.recovery_inputs import SheetCount
from ethernity.tasks.reviewed import ReviewedTask
from ethernity.tasks.run_ending import (
    EndingKind,
    RunEnding,
    RunStories,
    SaveWatch,
    ended_well,
    ending_from_error,
    ending_from_result,
    ending_from_stop,
    key_test_failed,
)
from ethernity.tasks.run_progress import Publish, RunEvents, RunProgress
from ethernity.tasks.shown_text import shown_text
from ethernity.tasks.task_types import TaskKey, TaskState
from ethernity.workflows.shared.events import event_session

# "left": the user went back, and the screen is about to close. Nothing starts from then on.
Mode = Literal["look", "running", "stopping", "ended", "left"]
Look = Literal["looking", "ready", "refused"]

_CHOOSE = Binding.Group("choose", compact=True)

# So many seconds the button that starts the run is on screen before it takes a press.
_TIME_TO_SEE = 0.25

# Seconds from one report to the next while only the number of files changes.
_BETWEEN_FILES = 0.08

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

# The keys of the next steps. The key stands beside its step, and the help has the words.
_STEP_KEYS: dict[StoryAct, tuple[str, str]] = {
    "open_pdfs": ("o", "open the PDFs"),
    "test_pdfs": ("t", "test a printed page"),
    "copy_fingerprint": ("y", "copy the fingerprint"),
}


class TaskStories(RunStories, Protocol):
    """All that one task says, from the last look to the end."""

    def confirm(self) -> RunStory: ...

    def running(self, progress: RunProgress) -> RunStory: ...


class Runs(Protocol):
    """Who allows one run at a time. This is the app."""

    def begin_run(self) -> ExecutionControl | None: ...

    def end_run(self, result: TaskExecutionResult | None) -> None: ...

    def request_cancel(self) -> bool: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RunJob:
    """What a task brings to the run screen.

    - ``folder`` is where the user is, for the second line of the screen.
    - ``secrets`` are the passphrases in use. No error text may show them.
    - ``plan`` has the PDFs, and ``draw`` tells how one of them looks. It reads files, so it is
      called in a thread, also during the run. It must not raise, which would close the app, and it
      needs its own copy of the task, or the papers can differ from what runs.
    - ``restored`` has the path and the size of every file that is restored, in the order in which
      the run writes them. Each has a small paper, and they are shown instead of the PDFs when the
      story asks for files.
    - ``told`` are the codes of warnings that the last look leaves out, because its story has them
      in its own words or the user has answered them before.
    - ``names`` has the kinds of PDF that this task calls something else. Below a narrow paper
      stands only the first word of a name.
    - ``places`` is where the task saves, as far as that is known before the run.
    - ``new_sheets`` is True when an update also makes new recovery sheets.
    - ``here`` is what the first line of the screen names, for example "backup 8d44f129". Without
      it that is the name of the task.
    - ``needed`` is how many of the sheets that this task makes open the backup. 0 without sheets.
    - ``older_sheets`` are the sheets of the original that open an update without sheets of its
      own. None when that takes the passphrase.
    - ``tested`` gives the name and the size of each file that goes into the backup, for the
      picture of the test that opens it. They come from what the task already knows, and not from
      another look at the disk. There can be many, so it is called in a thread. It must not raise.
    """

    task: TaskKey
    folder: Path
    state: TaskState = field(repr=False)
    stories: TaskStories = field(repr=False)
    secrets: tuple[str | None, ...] = field(repr=False)
    plan: PagePlan = PagePlan(documents=(), exact=True)
    draw: DrawPage | None = field(default=None, repr=False)
    restored: tuple[tuple[str, int], ...] = ()
    told: frozenset[str] = frozenset()
    names: Mapping[DocumentKind, str] = field(default_factory=dict)
    places: tuple[Path, ...] = ()
    new_sheets: bool = False
    here: str = ""
    needed: int = 0
    older_sheets: SheetCount | None = None
    tested: Callable[[], Sequence[tuple[str, int]]] | None = field(default=None, repr=False)


class _Reports:
    """Hands the reports of a run to the screen, from the midst of the task that makes them.

    ``failed`` is True once the screen raised an error there. That one is not of the task.
    """

    def __init__(self, publish: Publish) -> None:
        self.failed = False
        self._publish = publish

    def __call__(self, progress: RunProgress) -> None:
        arrived = False
        try:
            self._publish(progress)
            arrived = True
        finally:
            self.failed = self.failed or not arrived


class PacedReports:
    """Hands the reports of a run on, but not each of hundreds of files.

    Every report changes the large number in the panel. When one follows the other without a
    pause, Textual paints nothing until the last one. So a report that only counts more files is
    left out while the one before it is younger than ``_BETWEEN_FILES``. What it says is in the
    next one, and the last file always arrives. Only the thread of the run calls this.
    """

    def __init__(self, publish: Publish, clock: Callable[[], float]) -> None:
        self._publish = publish
        self._clock = clock
        self._passed: RunProgress | None = None
        self._passed_at = 0.0

    def __call__(self, progress: RunProgress) -> None:
        now = self._clock()
        if self._only_counts_files(progress) and now - self._passed_at < _BETWEEN_FILES:
            return
        self._passed, self._passed_at = progress, now
        self._publish(progress)

    def _only_counts_files(self, progress: RunProgress) -> bool:
        passed = self._passed
        if passed is None or progress.files_done in (passed.files_done, progress.files_total):
            return False
        return progress == replace(passed, files_done=progress.files_done)


def run_to_ending(
    job: RunJob, reviewed: ReviewedTask, control: ExecutionControl, publish: Publish
) -> RunEnding:
    """Run the approved task and tell how it ended. It looks at the disk, so call it in a thread.

    An error of ``publish`` is raised once the task has cleaned up.
    """

    reports = _Reports(publish)
    watch = SaveWatch(*job.places)
    events = RunEvents(
        job.task,
        control,
        reports,
        planned=job.plan.documents,
        new_sheets=job.new_sheets,
        on_folder=watch.expect,
    )
    # The stages are known now. How many PDFs there are is only a plan, until the task reports.
    publish(replace(events.progress, pdfs=None))

    result: object = None
    attempt = Attempt()
    with attempt, execution_session(control), event_session(events):
        result = reviewed.execute()
    if attempt.error is not None and reports.failed:
        raise attempt.error

    progress, stories = events.progress, job.stories
    if isinstance(attempt.error, OperationCancelled):
        return ending_from_stop(progress=progress, stories=stories)
    saved = watch.after()
    if attempt.error is not None:
        return ending_from_error(
            attempt.error, progress=progress, saved=saved, stories=stories, secrets=job.secrets
        )
    return ending_from_result(
        result, progress=progress, saved=saved, stories=stories, secrets=job.secrets
    )


class StoryPart(Vertical):
    """A part of the panel. It draws a part of the story, and is not there when that is empty."""

    story: reactive[RunStory] = reactive(RunStory(title="", sentence=""), recompose=True)


class Heading(StoryPart):
    """What this is about. After the run it has a sign, and says when there are notes below."""

    ending: reactive[RunEnding | None] = reactive(None, recompose=True)
    beside: reactive[RunStory] = reactive(RunStory(title="", sentence=""), recompose=True)

    def compose(self) -> ComposeResult:
        with Horizontal():
            if self.ending is not None:
                yield Label(_TONE_SIGNS[_tone(self.ending)], classes="sign")
            with Vertical():
                yield words_label(self.story.title, "title")
                yield words_label(self.story.sentence, "sentence")
                notes = len(self.story.notes) - len(self.beside.notes)
                if self.ending is not None and notes:
                    above = "files" if self.story.left == "files" else "pages"
                    known = format_count(notes, "thing")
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


class Notes(StoryPart):
    """Things to know: those of the story, and before the run those of the snapshot.

    Those that are ``over`` keep their room, but are not seen.
    """

    warnings: reactive[tuple[str, ...]] = reactive((), recompose=True)
    over: reactive[tuple[StoryText, ...]] = reactive((), recompose=True)

    def compose(self) -> ComposeResult:
        for note in (*self.story.notes, *map(StoryText, self.warnings)):
            with Horizontal(classes="note -over" if note in self.over else "note"):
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

    progress: reactive[RunProgress] = reactive(RunProgress(stages=()))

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


class RunScreen(DeskScreen[RunEnding | None]):
    """The last look at a task, its run, and how that ended.

    It opens at once and takes the snapshot that runs: what changes later has no part in it. The
    button that starts is off until then. ``mode`` says where the run is. The screen stays until the
    thread of the run has ended, and closes with the ending, or with None when nothing was run.

    What an ending says and offers is in its story. This screen only knows how to do it. What it
    can't do itself it tells the app with ``Left``.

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

    class Left(Message):
        """The user is done with the result, and the screen closes. It goes straight to the app.

        ``act`` is what the user chose there, or "go_back" after escape. It is None when the user
        left a task that is over. ``ending.task_is_over`` says whether the choices of the task are
        still there, which does not depend on ``act``.
        """

        def __init__(self, task: TaskKey, ending: RunEnding, act: StoryAct | None) -> None:
            super().__init__()
            self.task = task
            self.ending = ending
            self.act = act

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
    progress: reactive[RunProgress] = reactive(RunProgress(stages=()), bindings=True, init=False)
    ending: reactive[RunEnding | None] = reactive(None)
    story: reactive[RunStory] = reactive(RunStory(title="", sentence=""))
    # What the notes below the papers say. Files that are restored must not move, so there the
    # notes of the last look have their room from the start and keep it: see ``run.tcss``. An
    # ending that knows more says it in the panel, ``beside`` the files.
    below: reactive[RunStory] = reactive(RunStory(title="", sentence=""))
    over: reactive[tuple[StoryText, ...]] = reactive(())
    beside: reactive[RunStory] = reactive(RunStory(title="", sentence=""))
    drawn: reactive[Mapping[tuple[DocumentKind, int | None], Document]] = reactive(
        dict[tuple[DocumentKind, int | None], Document]
    )
    piles: reactive[tuple[Pile, ...]] = reactive(())
    planned: reactive[bool] = reactive(False)
    pdfs: reactive[tuple[PdfPlaces, ...]] = reactive(())
    test: reactive[TestFacts] = reactive(TestFacts())
    testing: reactive[bool] = reactive(False)
    tested: reactive[tuple[TestedFile, ...]] = reactive(())
    restored: reactive[FilesFacts] = reactive(FilesFacts())
    ticked: reactive[frozenset[StoryAct]] = reactive(frozenset[StoryAct]())

    def __init__(self, job: RunJob, runs: Runs, *, clock: Callable[[], float] = monotonic) -> None:
        super().__init__()
        # A choice that changes from here on belongs to the next look.
        self.job = replace(job, state=job.state.model_copy(deep=True))
        self._runs = runs
        self._clock = clock
        self._reviewed: ReviewedTask | None = None
        # What the system is opening now. A second key does not open it twice.
        self._opening: set[StoryAct] = set()
        self._facts = Overflow(classes="facts")
        # The opened backup of this run was shown long enough.
        self._was_read = False

    def compose(self) -> ComposeResult:
        yield Masthead(shown_text(self.job.here) or TASK_NAMES[self.job.task])
        where = FolderLine(classes="where")
        where.folder = self.job.folder
        yield where
        with Horizontal(classes="panels"):
            with Vertical(classes="left"):
                with Overflow(classes="pages"):
                    yield PageWall().data_bind(RunScreen.piles, RunScreen.planned)
                yield Press(self._clock).data_bind(
                    RunScreen.pdfs, RunScreen.test, RunScreen.testing
                )
                yield FilesPicture(self._clock).data_bind(facts=RunScreen.restored)
                yield Notes(classes="below").data_bind(RunScreen.over, story=RunScreen.below)
            with StoryPanel(classes="panel"):
                yield Heading().data_bind(RunScreen.story, RunScreen.ending, RunScreen.beside)
                with self._facts:
                    yield Reason().data_bind(RunScreen.story)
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
                    yield Notes().data_bind(RunScreen.story, RunScreen.warnings)
                    yield Notes(classes="beside").data_bind(story=RunScreen.beside)
                    yield RunRefusal().data_bind(RunScreen.refusal)
                yield Hint().data_bind(RunScreen.story)
                yield Answers(self._clock).data_bind(
                    RunScreen.story, RunScreen.look, RunScreen.mode
                )
                yield NextSteps().data_bind(RunScreen.story, RunScreen.ticked)
                yield Fingerprint().data_bind(RunScreen.story)
        yield KeyRow()

    def on_mount(self) -> None:
        self.story = self.below = self.job.stories.confirm()
        self._show_papers()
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
        every = (*reviewed.validation.issues, *reviewed.preview.warnings)
        issues = [issue for issue in every if issue.code not in self.job.told]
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
        if self.ending is not None:
            # Straight to the app: a screen that closes passes nothing on.
            self.app.post_message(self.Left(self.job.task, self.ending, act))
        self.dismiss(self.ending)

    # The run

    def _start(self) -> None:
        if self._reviewed is None:
            return
        control = self._runs.begin_run()
        if control is None:
            return
        # Nothing of an earlier run stays.
        self.ending = None
        self.below, self.over = self.job.stories.confirm(), ()
        self.beside = RunStory(title="", sentence="")
        self.ticked = frozenset()
        self._was_read = False
        self.set_reactive(RunScreen.progress, RunProgress(stages=()))
        self.mode = "running"
        self._show_progress()
        self.tested = ()
        if self.job.tested is not None:
            self.list_tested(self.job.tested)
        self._run_in_thread(self._reviewed, control)

    @work(thread=True, group="run", description="Make the files of the task")
    def _run_in_thread(self, reviewed: ReviewedTask, control: ExecutionControl) -> None:
        reports = PacedReports(self._publish, self._clock)
        ending = run_to_ending(self.job, reviewed, control, reports)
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
        self.story = story = message.ending.story
        if story.left == "files":
            known = self.below.notes
            self.over = tuple(note for note in known if note not in story.notes)
            more = tuple(note for note in story.notes if note not in known)
            self.beside = replace(story, notes=more)
        elif story.notes:
            self.below = story
        self.mode = "ended"
        self._show_papers()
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
        if ending is None or self.mode != "ended" or not self.is_active:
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
        elif act == "test_pdfs" and ending.result is not None and self._reviewed is not None:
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
        self.set_class(self.story.left == "files", "-files")
        self.set_class(any(step.state is None for step in self.story.steps), "-next")
        self.set_class(bool(self.story.hint), "-hint")

    def watch_progress(self) -> None:
        self._show_progress()

    def watch_drawn(self) -> None:
        self._show_papers()

    def watch_tested(self) -> None:
        self._show_papers()

    @on(Press.Through)
    def show_piles_again(self) -> None:
        # One that an earlier run has sent can arrive when the next run has already started.
        if self.test.backup_is_open:
            self._was_read = True
            self._show_papers()

    def _show_progress(self) -> None:
        self.story = self.job.stories.running(self.progress)
        self._show_papers()

    def _show_papers(self) -> None:
        papers = tuple(self._papers())
        self.planned = self.mode == "look" and not self.job.plan.exact
        self.piles = tuple(
            _pile(self.drawn[place], document, state, self.job.names.get(document.kind, ""))
            for document, state in papers
            if (place := (document.kind, document.number)) in self.drawn
        )
        self._show_press(papers)
        files, state = self.job.restored, self._files_state()
        done = len(files) if state == "saved" else self.progress.files_done
        self.restored = FilesFacts(files, done, state)
        missing = [paper for paper, _ in papers if (paper.kind, paper.number) not in self.drawn]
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

    def _show_press(self, papers: Sequence[tuple[DocumentPages, PaperState]]) -> None:
        """Give the press what the run says, and show it while that is more than the piles say."""

        states = {(document.kind, document.number): state for document, state in papers}
        self.pdfs = tuple(self._places(states))
        self.test = self._test(states)
        self.testing = self.test.backup is not None
        self.set_class(self._is_pressing(), "-pressing")

    def _is_pressing(self) -> bool:
        if self.mode == "look" or self._was_read:
            return False
        if self.ending is not None:
            # A test that failed stays to be looked at. One that passed stays until it was read,
            # but an opened backup beside words that nothing was saved would look like a saved one.
            is_good = self.test.backup_is_open and ended_well(self.ending)
            return self.testing and (self.test.failed or is_good)
        return self.testing or bool(self.pdfs)

    def _places(self, states: Mapping[_Place, PaperState]) -> Iterable[PdfPlaces]:
        """A place for every page, as long as the run makes the PDFs that were counted."""

        pdfs = self.progress.printed(self.job.plan)
        if any(_place(pdf.document) not in self.drawn for pdf in pdfs):
            return
        for pdf in pdfs:
            state = states.get(_place(pdf.document), "empty")
            if self.progress.stopping and pdf.checked:
                # Its pages that were read back are given up like those of the finished PDFs.
                state = "given up"
            yield PdfPlaces(self._pile_of(pdf.document, state), pdf.drawn, pdf.checked)

    def _test(self, states: Mapping[_Place, PaperState]) -> TestFacts:
        """How far the test of the key is. Empty before it, and until its papers can be shown.

        The papers are those that the run has made: a plan can name other sheets, or none.
        """

        progress, ending = self.progress, self.ending
        papers = [paper for paper in progress.finished if paper.kind in ("backup", "sheet")]
        backups = [paper for paper in papers if paper.kind == "backup"]
        sheets = [paper for paper in papers if paper.kind == "sheet"]
        # Without its sheets the picture would say that the passphrase itself is tested.
        lacks_sheets = self.job.needed > 0 and not sheets
        if not progress.testing or not backups or lacks_sheets:
            return TestFacts()
        if any(_place(paper) not in self.drawn for paper in papers):
            return TestFacts()
        return TestFacts(
            backup=self._pile_of(backups[0], states.get(_place(backups[0]), "checked")),
            sheets=tuple(
                self._pile_of(sheet, states.get(_place(sheet), "checked")) for sheet in sheets
            ),
            parts=progress.test.parts(len(sheets), self.job.needed),
            key_is_back=progress.test.key_is_back,
            backup_is_open=progress.test.backup_is_open,
            failed=ending is not None and key_test_failed(ending, progress),
            files=self._files_in(progress) if progress.test.backup_is_open else (),
        )

    def _files_in(self, progress: RunProgress) -> tuple[TestedFile, ...]:
        """The files of the job, or else those that the run says it has loaded."""

        return self.tested or tuple(TestedFile(name, size) for name, size in progress.loaded)

    def _pile_of(self, document: DocumentPages, state: PaperState) -> Pile:
        drawn, name = self.drawn[_place(document)], self.job.names.get(document.kind, "")
        return _pile(drawn, document, state, name)

    def _papers(self) -> Iterable[tuple[DocumentPages, PaperState]]:
        """Every PDF, in order, with what is known to have happened to it."""

        planned, progress = self.job.plan.documents, self.progress
        if self.mode == "look":
            yield from ((document, "inked") for document in planned)
            return
        if self.ending is not None:
            yield from self._papers_after(self.ending)
            return
        done = "given up" if progress.stopping else "checked"
        yield from ((document, done) for document in progress.finished)

        waiting = self._not_finished()
        if progress.document is not None:
            is_drawn = progress.pages is not None and progress.page >= progress.pages
            state: PaperState = "checking" if is_drawn else "preparing"
            yield self._current(progress.document, waiting), "empty" if progress.stopping else state
            waiting = waiting[1:]
        yield from ((document, "empty") for document in waiting)

    def _not_finished(self) -> tuple[DocumentPages, ...]:
        """The planned PDFs that are still to come."""

        planned, progress = self.job.plan.documents, self.progress
        # The plan no longer holds when the task turns out to make something else.
        holds = progress.pdfs in (None, len(planned))
        return planned[len(progress.finished) :] if holds else ()

    def _current(self, kind: DocumentKind, waiting: tuple[DocumentPages, ...]) -> DocumentPages:
        """The PDF that the run is at. Until it says how many pages that has, the plan does."""

        pages = self.progress.pages
        if pages is None:
            pages = next((document.pages for document in waiting), None)
        return DocumentPages(kind=kind, pages=pages, number=self.progress.document_number)

    def _papers_after(self, ending: RunEnding) -> Iterable[tuple[DocumentPages, PaperState]]:
        """What the ending means for every PDF. One that may be gone has no tick."""

        progress = self.progress
        gone = ending.kind == "partly_done" and ending.saved == "there"
        partly = _lacks_its_sheets(ending)
        if ending.saved == "nothing":
            made: PaperState = "unsaved"
        elif ending.saved == "unknown" or (gone and ending.result is not None and not partly):
            made = "inked"
        else:
            made = "checked"

        if self.job.new_sheets and partly:
            # The sheets are saved together or not at all, also those that were drawn.
            saved = (document for document in progress.finished if document.kind != "sheet")
            yield from ((document, made) for document in saved)
            sheets = (paper for paper in self.job.plan.documents if paper.kind == "sheet")
            yield from ((document, "failed") for document in sheets)
            return

        yield from ((document, made) for document in progress.finished)
        waiting = self._not_finished()
        if progress.document is not None and ending.kind != "stopped":
            yield self._current(progress.document, waiting), "failed"
            waiting = waiting[1:]
        yield from ((document, "unmade") for document in waiting)

    @work(group="papers", exclusive=True, description="Read how the pages look")
    async def draw_documents(self, draw: DrawPage, documents: list[DocumentPages]) -> None:
        def draw_all() -> dict[tuple[DocumentKind, int | None], Document]:
            return {(document.kind, document.number): draw(document) for document in documents}

        self.drawn = {**self.drawn, **await asyncio.to_thread(draw_all)}

    @work(group="tested", exclusive=True, description="List the files that go into the backup")
    async def list_tested(self, tested: Callable[[], Sequence[tuple[str, int]]]) -> None:
        files = await asyncio.to_thread(tested)
        self.tested = tuple(TestedFile(name, size) for name, size in files)


class RunRefusal(Static):
    """Why the run can't start."""

    refusal: reactive[str] = reactive("", layout=True)

    def render(self) -> Content:
        return Content("\n".join(map(shown_text, self.refusal.splitlines())))


def _tone(ending: RunEnding) -> Tone:
    tone = _TONES.get(ending.kind, "bad" if ending.saved == "nothing" else "partly")
    return "careful" if tone == "good" and ending.story.careful else tone


def _lacks_its_sheets(ending: RunEnding) -> bool:
    """Whether the backup is saved, but none of the sheets that were to go with it."""

    return ending.result is not None and ending.result.status == "partially_succeeded"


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


__all__ = ["RunJob", "RunScreen", "Runs", "TaskStories"]
