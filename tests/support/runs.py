"""Open the last look and the run over an empty Home, with a run that waits for the test."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from itertools import takewhile
from pathlib import Path
from threading import Event
from typing import Any
from unittest import mock

from pydantic import PrivateAttr
from pypdf import PdfWriter
from textual import events, on
from textual.widget import Widget
from textual.widgets import Button, Digits, Label

from ethernity.app.desk.app import DeskApp
from ethernity.app.desk.execution.backup_ending import BackupStories
from ethernity.app.desk.execution.endings import RunStory
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding, RunResult, SuccessKind
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.pictures.wall import PageWall
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.page_plan import DocumentPages
from ethernity.app.desk.screens import backup as new_backup
from ethernity.app.desk.screens.run import Answer, NextStep, RunScreen, StoryPanel
from ethernity.app.desk.task_types import TaskModels
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.execution_control import ExecutionControl, begin_final_write, cancellation_point
from ethernity.jobs.backup import service
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.shared import events as job_events
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import Phase, report
from ethernity.publication import (
    create_sibling_staging_dir,
    discard_staging_directory,
    promote_staged_directory,
)
from tests.support.cells import drawing
from tests.support.desk import Desk, OpenDialog, open_desk
from tests.support.samples import ARCHIVE
from tests.support.screens import made_up_backup_count
from tests.support.waiting import PATIENCE, wait_for_the_test

PASSPHRASE = "plum orbit candle"
FINGERPRINT = "5ad07c13e96b4f2288c1d0b7f3a6915e4c7be2190ad86f35b1e47092cd58a3f6"


def _read_back(number: int, document: DocumentPages) -> dict[str, list[job_events.Event]]:
    """A point for each page of a PDF that is read back from it."""
    pages = document.pages or 1
    return {
        f"page {page} of {number}": [job_events.PageChecked(document.kind, page, pages)]
        for page in range(1, pages + 1)
    }


def _tested(needed: int) -> dict[str, list[job_events.Event]]:
    """The points of the test of the key, for a backup that ``needed`` sheets open."""
    sheets = {
        f"shard {number}": [job_events.SheetRead(number, needed, number)]
        for number in range(1, needed + 1)
    }
    key = {"key": [job_events.KeyCheck.KEY]} if needed else {}
    return sheets | key | {"open": [job_events.KeyCheck.OPEN]}


def _script(
    documents: tuple[DocumentPages, ...],
    needed: int | None = None,
    loaded: tuple[tuple[str, int], ...] = (),
) -> dict[str, list[job_events.Event]]:
    """What the core tells at each point of a backup, in order. See ``HeldRun``."""
    files = [job_events.LoadedFiles(loaded)] if loaded else []
    script: dict[str, list[job_events.Event]] = {
        "reading": [Phase.CONFIGURATION, Phase.INPUT, *files],
        "encrypting": [Phase.PREPARE, Phase.ENCRYPT],
        "drawing": [
            Phase.OUTPUT,
            Phase.RENDER,
            job_events.Documents(len(documents)),
        ],
    }
    for number, document in enumerate(documents, 1):
        pages = document.pages or 1
        script[f"begin {number}"] = [job_events.PageDrawn(document.kind, 0, pages)]
        script[f"drawn {number}"] = [job_events.PageDrawn(document.kind, pages, pages)]
        if needed is not None:
            script |= _read_back(number, document)
        script[f"checked {number}"] = [
            job_events.DocumentDone(
                document.kind,
                number,
                len(documents),
                document.number,
                document.total,
            )
        ]
    script["testing"] = [Phase.VERIFY]
    if needed is not None:
        script |= _tested(needed)
    return script | {"saving": [Phase.SAVE], "end": []}


def blank_pdf(path: Path, pages: int) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=100, height=100)
    writer.write(path)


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
        self.states: list[BackupRequest | RebuildRequest] = []
        self.look = Event()
        self.look.set()
        self.error: BaseException | None = None
        self.warnings: list[job_events.Event] = []
        self.afterwards: Callable[[RunResult], Any] = lambda result: result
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

    def play(self, state: BackupRequest | RebuildRequest) -> BackupResult:
        self.states.append(state)
        if isinstance(state, RebuildRequest):
            assert state.output_dir is not None
            folder = state.output_dir
        else:
            folder = state.destination().parent
        place = folder / "backup-0123456789abcdef"
        staging = create_sibling_staging_dir(place)
        documents = iter(self._documents)
        paths: dict[DocumentKind, list[Path]] = {}
        try:
            for point, events in self._script.items():
                self._reached[point].set()
                wait_for_the_test(self._gates[point], f"the run to {point!r}")
                if self.error is not None:
                    raise self.error
                cancellation_point()
                if point.startswith("drawn"):
                    made = next(documents)
                    path = place / f"{point}.pdf"
                    blank_pdf(staging / path.name, made.pages or 1)
                    paths.setdefault(made.kind, []).append(path)
                if point == "testing":
                    for warning in self.warnings:
                        report(warning)
                if point == "saving":
                    begin_final_write()
                    report(job_events.Destination(place))
                for event in events:
                    report(event)
            promote_staged_directory(staging, place)
        finally:
            # A run that was stopped or failed cleans up. After saving there is nothing left here.
            if staging.exists():
                discard_staging_directory(staging)
        fingerprint = bytes.fromhex(FINGERPRINT)
        return self.afterwards(
            BackupResult(
                doc_id=fingerprint[:8],
                doc_hash=fingerprint,
                signing_key_preserved=True if isinstance(state, RebuildRequest) else None,
                qr_path=paths["backup"][0],
                recovery_path=paths["guide"][0],
                shard_paths=tuple(paths.get("sheet", ())),
                signing_key_shard_paths=tuple(paths.get("signing_sheet", ())),
                kit_index_path=paths["inventory"][0] if "inventory" in paths else None,
            )
        )

    @contextmanager
    def held_job(self) -> Iterator[None]:
        """Hold the review after capturing the choices, then let the test drive execution."""
        capture = ReviewedTask.capture

        def review(request: BackupRequest) -> ReviewedTask:
            reviewed = capture(request)
            wait_for_the_test(self.look, "the last look")
            return reviewed

        with (
            mock.patch.object(ReviewedTask, "capture", review),
            mock.patch.object(service, "create_backup", self.play),
        ):
            yield


class HeldBackup(BackupRequest):
    """What the user entered for a backup, which then runs as ``run`` says."""

    _run: HeldRun = PrivateAttr(default_factory=HeldRun)

    @property
    def run(self) -> HeldRun:
        return self._run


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

    def done(self, kind: SuccessKind, result: BackupResult, progress: RunProgress) -> RunStory:
        return replace(BackupStories.done(self, kind, result, progress), **self.ends)


def backup_job(
    state: BackupRequest,
    *,
    look: Mapping[str, Any] | None = None,
    runs: Mapping[str, Any] | None = None,
    ends: Mapping[str, Any] | None = None,
    **changes: Any,
) -> RunJob:
    """What New backup gives to the run screen. ``changes`` make it the job of another task."""
    count = made_up_backup_count(state)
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
        return [
            pile.state for pile in self.host.screen.query_one(".pages PageWall", PageWall).piles
        ]

    @property
    def free_beside_the_papers(self) -> tuple[int, int]:
        """How many columns are empty at the left and at the right of all papers on the wall."""
        wall = self.host.screen.query_one(".pages PageWall", PageWall)
        around = wall.screen.query_one(".left")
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

    def place_lines(self, start: str) -> list[str]:
        """The lines of the panel from the one that begins with ``start`` to the next empty one."""
        text = self.desk.text
        lines = self.panel_lines(text)
        for at, line in enumerate(lines):
            if line.startswith(start):
                return [*takewhile(bool, lines[at:])]
        raise AssertionError(f"No line of the panel begins with {start!r}. Screen:\n{text}")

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
    with state.run.held_job():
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


NEW_FOLDER = ARCHIVE / f"backup-{FINGERPRINT[:16]}"


__all__ = [
    "FINGERPRINT",
    "HeldBackup",
    "HeldRun",
    "OpenRun",
    "PASSPHRASE",
    "backup_job",
    "blank_pdf",
    "held_backup",
    "open_run",
]
