"""Open the last look and the run over an empty Home, with a run that waits for the test."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from itertools import takewhile
from pathlib import Path
from threading import Event
from typing import Any

from pydantic import PrivateAttr
from textual import events, on
from textual.widget import Widget
from textual.widgets import Button, Digits, Label

from ethernity.app.desk import backup as new_backup
from ethernity.app.desk.app import DeskApp, TaskModels
from ethernity.app.desk.controls import FileTree
from ethernity.app.desk.pictures import PageWall
from ethernity.app.desk.run_screen import Answer, NextStep, RunJob, RunScreen, StoryPanel
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.execution_control import (
    ExecutionControl,
    begin_final_write,
    cancellation_point,
)
from ethernity.publication import (
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.endings import RunStory
from ethernity.tasks.endings.backup import BackupStories
from ethernity.tasks.models import (
    CreatedDocument,
    DocumentKind,
    TaskExecutionResult,
    TaskResultDetail,
)
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.run_ending import RunEnding, SuccessKind
from ethernity.tasks.run_progress import RunProgress
from ethernity.tasks.settings import SettingsTaskState
from ethernity.workflows.shared.events import emit_event
from tests.support.desk import PATIENCE, Desk, drawing, open_desk, wait_for_the_test
from tests.support.desk_backup import quick_count
from tests.support.desk_dialogs import OpenDialog

Told = tuple[str, dict[str, Any]]

PASSPHRASE = "plum orbit candle"
FINGERPRINT = "5ad07c13e96b4f2288c1d0b7f3a6915e4c7be2190ad86f35b1e47092cd58a3f6"
# What the core calls each document while it draws it, and when it has checked it.
_IN_THE_CORE: dict[DocumentKind, tuple[str, str]] = {
    "backup": ("main", "qr_document"),
    "guide": ("recovery", "recovery_document"),
    "inventory": ("kit_index", "recovery_kit_index"),
    "sheet": ("shard", "shard_document"),
    "signing_sheet": ("signing_key_shard", "signing_key_shard_document"),
}


def _phase(name: str) -> Told:
    return "phase", {"id": name, "label": "Raw label of the core"}


def _count(phase: str, done: int, total: int, unit: str, **details: object) -> Told:
    return "progress", {
        "phase": phase,
        "current": done,
        "total": total,
        "unit": unit,
        "label": None,
        "details": details,
    }


def _read_back(number: int, document: DocumentPages) -> dict[str, list[Told]]:
    """A point for each page of a PDF that is read back from it."""
    drawn, _ = _IN_THE_CORE[document.kind]
    pages = document.pages or 1
    return {
        f"page {page} of {number}": [
            _count("render", page, pages, "checked pages", document_type=drawn)
        ]
        for page in range(1, pages + 1)
    }


def _tested(needed: int) -> dict[str, list[Told]]:
    """The points of the test of the key, for a backup that ``needed`` sheets open."""
    sheets = {
        f"sheet {number}": [_count("verify", number, needed, "sheets", shard=number)]
        for number in range(1, needed + 1)
    }
    key = {"key": [_count("verify", 1, 1, "keys")]} if needed else {}
    return sheets | key | {"open": [_count("verify", 1, 1, "backups")]}


def _script(
    documents: tuple[DocumentPages, ...],
    needed: int | None = None,
    loaded: tuple[tuple[str, int], ...] = (),
) -> dict[str, list[Told]]:
    """What the core tells at each point of a backup, in order. See ``HeldRun``."""
    files = [_count("input", len(loaded), len(loaded), "files", files=loaded)] if loaded else []
    script = {
        "reading": [_phase("configuration"), _phase("input"), *files],
        "encrypting": [_phase("prepare"), _phase("encrypt")],
        "drawing": [
            _phase("output"),
            _phase("render"),
            _count("render", 0, len(documents), "documents"),
        ],
    }
    for number, document in enumerate(documents, 1):
        drawn, checked = _IN_THE_CORE[document.kind]
        pages = document.pages or 1
        script[f"begin {number}"] = [_count("render", 0, pages, "pages", document_type=drawn)]
        script[f"drawn {number}"] = [_count("render", pages, pages, "pages", document_type=drawn)]
        if needed is not None:
            script |= _read_back(number, document)
        script[f"checked {number}"] = [
            _count("render", number, len(documents), "documents", kind=checked)
        ]
    script["testing"] = [_phase("verify")]
    if needed is not None:
        script |= _tested(needed)
    return script | {"saving": [_phase("save")], "end": []}


class HeldRun:
    """A backup that writes real files, and goes on to a point only when the test lets it.

    The points are "reading", "encrypting", "drawing", then "begin 1", "drawn 1" and "checked 1"
    for each PDF, then "testing", "saving" and "end".

    Told how many sheets open the backup, it also reports each page that it reads back, and each
    part of the test. Then "page 3 of 1" is a point for page 3 of the first PDF, before
    "checked 1", and "sheet 1", "sheet 2", "key" and "open" come after "testing".

    ``error`` is raised at the next point. ``warnings`` are told while the key is tested. After the
    PDFs are in place ``afterwards`` gets the result, and gives or raises what the run ends with.
    """

    def __init__(self) -> None:
        self.states: list[BackupTaskState] = []
        self.look = Event()
        self.look.set()
        self.error: BaseException | None = None
        self.warnings: list[dict[str, Any]] = []
        self.afterwards: Callable[[TaskExecutionResult], Any] = lambda result: result
        # The name and the size of each file that the run says it has loaded, set before
        # ``prepare``.
        self.loaded: tuple[tuple[str, int], ...] = ()
        self._documents: tuple[DocumentPages, ...] = ()
        self._gates: dict[str, Event] = {}
        self._reached: dict[str, Event] = {}

    def __deepcopy__(self, memo: object) -> HeldRun:
        # The state is copied for the snapshot and for the run. All copies wait for this test.
        return self

    def prepare(self, documents: tuple[DocumentPages, ...], *, needed: int | None = None) -> None:
        """Make these PDFs. With ``needed`` sheets that open the backup, report every step."""
        self._documents = documents
        self._script = _script(documents, needed, self.loaded)
        self.hold()

    def hold(self) -> None:
        """Wait at every point again, for another run."""
        self._gates = {point: Event() for point in self._script}
        self._reached = {point: Event() for point in self._script}

    @property
    def points(self) -> list[str]:
        """Every point of this run, in order."""
        return [*self._script]

    def go_on_to(self, point: str) -> None:
        for name, gate in self._gates.items():
            gate.set()
            if name == point:
                return
        raise AssertionError(f"There is no point {point!r}")

    def wait_before(self, point: str) -> None:
        """Let the run go on to just before a point, and wait in a thread until it is there."""
        names = list(self._gates)
        for name in names[: names.index(point)]:
            self._gates[name].set()
        if not self._reached[point].wait(PATIENCE):
            raise TimeoutError(f"The run never came to {point!r}")

    def release(self) -> None:
        self.look.set()
        for gate in self._gates.values():
            gate.set()

    def play(self, state: BackupTaskState) -> Any:
        self.states.append(state)
        place = state.destination().parent / "backup-0123456789abcdef"
        staging = create_sibling_staging_dir(place)
        documents: list[CreatedDocument] = []
        try:
            for point, events in self._script.items():
                self._reached[point].set()
                wait_for_the_test(self._gates[point], f"the run to {point!r}")
                if self.error is not None:
                    raise self.error
                cancellation_point()
                if point.startswith("drawn"):
                    (staging / f"{point}.pdf").write_text("a page", encoding="utf-8")
                    made = self._documents[len(documents)]
                    path = place / f"{point}.pdf"
                    documents.append(CreatedDocument(path, made.kind, made.pages or 1))
                if point == "testing":
                    for warning in self.warnings:
                        emit_event("warning", **warning)
                if point == "saving":
                    begin_final_write()
                    emit_event("destination", path=str(place))
                for name, payload in events:
                    emit_event(name, **payload)
            promote_staged_directory(staging, place)
        finally:
            # A run that was stopped or failed cleans up. After saving there is nothing left here.
            if staging.exists():
                discard_staging_directory(staging)
        paths = tuple(document.path for document in documents)
        identity = TaskResultDetail(key="doc_hash", label="Full fingerprint", value=FINGERPRINT)
        return self.afterwards(
            TaskExecutionResult(
                status="succeeded",
                message="Backup documents created.",
                output_paths=paths,
                recovery_check_paths=paths,
                details=(identity,),
                documents=tuple(documents),
            )
        )


class HeldBackup(BackupTaskState):
    """What the user entered for a backup, which then runs as ``run`` says."""

    _run: HeldRun = PrivateAttr(default_factory=HeldRun)

    @property
    def run(self) -> HeldRun:
        return self._run

    def prepare_review(self) -> None:
        wait_for_the_test(self._run.look, "the last look")

    def execute(self) -> TaskExecutionResult:
        return self._run.play(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class OtherStories(BackupStories):
    """The words of a backup, with what another task says in ``look``, ``runs`` and ``ends``."""

    look: Mapping[str, Any] = field(default_factory=dict)
    runs: Mapping[str, Any] = field(default_factory=dict)
    ends: Mapping[str, Any] = field(default_factory=dict)

    def confirm(self) -> RunStory:
        return replace(BackupStories.confirm(self), **self.look)

    def running(self, progress: RunProgress) -> RunStory:
        return replace(BackupStories.running(self, progress), **self.runs)

    def done(
        self, kind: SuccessKind, result: TaskExecutionResult, progress: RunProgress
    ) -> RunStory:
        return replace(BackupStories.done(self, kind, result, progress), **self.ends)


def backup_job(
    state: BackupTaskState,
    *,
    look: Mapping[str, Any] | None = None,
    runs: Mapping[str, Any] | None = None,
    ends: Mapping[str, Any] | None = None,
    **changes: Any,
) -> RunJob:
    """What New backup gives to the run screen. ``changes`` make it the job of another task."""
    count = quick_count(state)
    words = {"look": look or {}, "runs": runs or {}, "ends": ends or {}}
    stories = replace(OtherStories.of(state, count), **words)
    job = new_backup.backup_job(state, count, Path.cwd())
    return replace(job, stories=stories, **changes)


class HeldClock:
    """A clock that stands still until the test moves it."""

    def __init__(self) -> None:
        self.now = 100.0
        self.looks = 0

    def __call__(self) -> float:
        self.looks += 1
        return self.now


class RunHost(DeskApp):
    """The desk. It keeps what the run screen asks of the app and what it tells."""

    def __init__(self) -> None:
        settings = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)
        settings.set_setting_value("ui_no_animations", True)
        super().__init__(TaskModels.fresh(settings))
        self.asked_for_help = 0
        self.controls: list[ExecutionControl] = []
        self.descriptions: set[str] = set()
        self.said: list[str] = []
        # How many messages of the run the desk had handled when the user stopped it.
        self.said_when_stopped: int | None = None
        self.left: list[RunScreen.Left] = []

    def begin_run(self) -> ExecutionControl | None:
        control = super().begin_run()
        if control is not None:
            self.controls.append(control)
        return control

    def request_cancel(self) -> bool:
        self.said_when_stopped = len(self.said)
        return super().request_cancel()

    @on(RunScreen.HelpAsked)
    def note_help(self, message: RunScreen.HelpAsked) -> None:
        # The app would open the help. These tests stay on the run screen.
        message.prevent_default()
        self.asked_for_help += 1

    @on(RunScreen.Left)
    def note_leaving(self, message: RunScreen.Left) -> None:
        self.left.append(message)

    @on(RunScreen.Progressed)
    @on(RunScreen.Ended)
    def note_message(self, message: RunScreen.Progressed | RunScreen.Ended) -> None:
        self.said.append(repr(message))
        self.descriptions |= {f"{worker.name} {worker.description}" for worker in self.workers}


class OpenRun(OpenDialog):
    """The last look or the run on screen."""

    host: RunHost

    def __init__(self, desk: Desk, host: RunHost, state: HeldBackup) -> None:
        super().__init__(desk, host)
        self.state = state
        self.run = state.run
        self.clock = HeldClock()
        self.enters = 0

    @property
    def number(self) -> list[str]:
        """The big numbers."""
        return [digits.value for digits in self.host.screen.query(Digits)]

    @property
    def papers(self) -> list[str]:
        """How each PDF looks on the wall."""
        return [pile.state for pile in self.host.screen.query_one(PageWall).piles]

    @property
    def free_beside_the_papers(self) -> tuple[int, int]:
        """How many columns are empty at the left and at the right of all papers on the wall."""
        wall = self.host.screen.query_one(PageWall)
        around = wall.screen.query_one(FileTree).parent
        assert isinstance(around, Widget)
        rows = drawing(wall).halves
        ground = rows[0][0]
        used = [at for at in range(wall.size.width) if any(row[at] != ground for row in rows)]
        left = wall.content_region.x - around.region.x + used[0]
        return left, around.region.width - left - (used[-1] - used[0] + 1)

    @property
    def ending(self) -> RunEnding | None:
        screen = self.host.screen
        return screen.ending if isinstance(screen, RunScreen) else None

    @property
    def buttons(self) -> list[str]:
        """What the buttons say, the first one first."""
        return [str(button.label) for button in self.host.screen.query(Answer)]

    @property
    def ticks(self) -> list[str]:
        """The next steps that have a tick."""
        return [item.step.text for item in self.host.screen.query(NextStep) if item.done]

    @property
    def covered_by_a_scroll_bar(self) -> list[str]:
        """The words in the panel that touch a scroll bar or lie below one."""
        panel = self.host.screen.query_one(StoryPanel)
        bars = [part.vertical_scrollbar for part in panel.query() if part.show_vertical_scrollbar]
        assert bars, "There is no scroll bar in the panel"
        return [
            str(label.content)
            for label in panel.query(Label)
            for bar in bars
            if label.region.grow((0, 1, 0, 0)).overlaps(bar.region)
        ]

    def says(self, *words: str) -> bool:
        """Whether the screen shows these words, also when the panel breaks them into lines."""
        text = self.desk.text
        panel = " ".join(" ".join(self._panel_lines(text)).split())
        return all(word in panel or word in text for word in words)

    def place_lines(self, start: str) -> list[str]:
        """The lines of the panel from the one that begins with ``start`` to the next empty one."""
        lines = self._panel_lines(self.desk.text)
        first = next(at for at, line in enumerate(lines) if line.startswith(start))
        return [*takewhile(bool, lines[first:])]

    def _panel_lines(self, text: str) -> list[str]:
        """What the panel has of each line of the screen."""
        region = self.host.screen.query_one(StoryPanel).region
        return [line[region.x + 1 : region.right].strip() for line in text.splitlines()]

    @property
    def footer(self) -> list[str]:
        """What the line of keys says can be done."""
        shown = [active.binding for active in self.host.screen.active_bindings.values()]
        return [binding.description for binding in shown if binding.show]

    async def wait_for_button(self) -> None:
        """Wait until the button that starts is on, and drawn. It takes no press yet."""
        await self.desk.until(
            lambda: "go" in self.footer and self._start_is_drawn(), "the button that starts"
        )

    def _start_is_drawn(self) -> bool:
        # Its time starts when it is drawn. Moving the clock before that would lose the press.
        starts = [answer for answer in self.host.screen.query(Answer) if answer.act == "create"]
        return any(not start.disabled and str(start.label) in self.desk.text for start in starts)

    def press_enter_with_the_focus(self) -> None:
        """Press enter at the moment when a button gets the focus, before it is drawn."""
        # Textual stops a key that was made while a screen handles something of its own.
        key = events.Key("enter", None)

        def enter(focused: Widget | None) -> None:
            if isinstance(focused, Answer):
                self.enters += 1
                self.host.post_message(key)

        screen = self.host.screen
        screen.watch(screen, "focused", enter, init=False)

    async def wait_for_look(self) -> None:
        """Wait until the run can be started."""
        await self.wait_for_button()
        self.clock.now += 0.25

    async def start(self) -> None:
        await self.wait_for_look()
        await self.press("enter")
        await self.desk.until(lambda: bool(self.run.states), "the run")

    async def go_before(self, point: str) -> None:
        """Let the run go on, and wait until it has done all that comes before a point."""
        await asyncio.to_thread(self.run.wait_before, point)

    async def go_to_the_end(self) -> None:
        """Let the run end, however it does, and wait for the ending and its buttons."""
        self.run.release()
        await self.desk.until(
            lambda: self.ending is not None and "go" in self.footer, "the ending of the run"
        )

    async def finish(self, *words: str) -> None:
        """Make the whole backup, and wait for words of its ending."""
        await self.start()
        await self.go_to_the_end()
        await self.wait_to_see(*words)

    async def go_back_while_the_button_acts(self) -> None:
        """Go back when the button is pressed, but its message has only just reached the screen.

        Enter and a quick escape do this. How quick differs from one machine to the next, so this
        sends the message itself.
        """
        screen = self.host.screen
        assert isinstance(screen.focused, Button)
        screen.post_message(Button.Pressed(screen.focused))
        await self.host.run_action("screen.back")
        await self.desk.settle()

    def report_again(self, progress: RunProgress) -> None:
        """Send a report the way the thread of the run does."""
        self.host.screen.post_message(RunScreen.Progressed(progress))

    def report_many_files(self, count: int) -> None:
        """Send a report for each of so many files, all before the screen can draw the first."""
        progress = self.host.progress
        assert progress is not None
        for number in range(1, count + 1):
            self.report_again(replace(progress, files_done=number, files_total=count))

    async def go_on_to(self, point: str, *words: str) -> None:
        """Let the run go on, and wait for words that the screen shows then."""
        self.run.go_on_to(point)
        await self.wait_to_see(*words)


def held_backup(records: Path, **choices: Any) -> HeldBackup:
    """A backup of one file, that saves in its own folder beside it."""
    save_in = records.parent / "paper"
    save_in.mkdir(exist_ok=True)
    choices = {"output_dir": save_in, "config_path": DEFAULT_CONFIG_PATH} | choices
    return HeldBackup(input_paths=[records / "notes.txt"], **choices)


@asynccontextmanager
async def open_run(
    state: HeldBackup,
    *,
    size: tuple[int, int] = (120, 36),
    job: Callable[[HeldBackup], RunJob] = backup_job,
) -> AsyncIterator[OpenRun]:
    """Open the last look at a backup. At the end a run that still waits goes on to its end."""
    host = RunHost()
    host.tasks.backup = state
    run_job = job(state)
    state.run.prepare(run_job.plan.documents)
    async with open_desk(host, size=size) as desk:
        opened = OpenRun(desk, host, state)
        screen = RunScreen(run_job, host, clock=opened.clock)
        host.call_later(host.push_screen, screen, opened.answers.append)
        try:
            await desk.until(lambda: host.screen is screen, "the last look")
            yield opened
        finally:
            state.run.release()
            if not desk.closed:
                await desk.until(
                    lambda: not host.busy or not state.run.states, "the end of the run"
                )


__all__ = [
    "FINGERPRINT",
    "PASSPHRASE",
    "HeldBackup",
    "HeldRun",
    "OpenRun",
    "backup_job",
    "held_backup",
    "open_run",
]
