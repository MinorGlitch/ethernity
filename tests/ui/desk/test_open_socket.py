"""How a task joins the opened backup. The panel here belongs to the test.

It does everything that a panel can: it shows what it is given, asks for each thing that it can't do
itself, has keys, a field to type in and a dialog, and starts a run.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Input, Static

from ethernity.app.desk.dialogs import PassphraseDialog, TaskScreen
from ethernity.app.desk.run_screen import RunJob
from ethernity.app.desk.task_panel import BarFacts, TaskPanel
from ethernity.tasks.backup_snapshot import BackupSource
from ethernity.tasks.endings import StoryAct, StoryButton
from ethernity.tasks.models import TaskExecutionResult, TaskValidation
from ethernity.tasks.readiness import Readiness
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.run_ending import RunEnding
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records
from tests.support.desk_open import (
    MadeUp,
    OpenBackupDesk,
    locked_snapshot,
    open_backup,
    open_snapshot,
)
from tests.support.desk_run import OtherStories, backup_job, held_backup

PAPER = Path("/visual-fixtures/restored-files/notes.txt")
PAGES = BackupSource("folder", (Path("/visual-fixtures/backup-8d44f129"),))


class QuickRestore(RestoreTaskState):
    """A restore that saves in no time, whatever is in the backup."""

    def validate_task(self) -> TaskValidation:
        return TaskValidation(sections=())

    def prepare_review(self) -> None:
        """There is nothing to look at."""

    def execute(self) -> TaskExecutionResult:
        return TaskExecutionResult(status="succeeded", message="restored", output_paths=(PAPER,))


def _job(folder: Path) -> RunJob:
    """A job of Restore with the words of a backup. It ends with a way on."""
    job = backup_job(held_backup(some_records(folder)))
    assert isinstance(job.stories, OtherStories)
    buttons = (StoryButton("open_pdfs", "Open the PDFs"), StoryButton("only_sheets", "Only shards"))
    stories = replace(job.stories, ends={"buttons": buttons})
    return replace(job, task="restore", state=QuickRestore(), stories=stories)


class StandIn(TaskPanel):
    HAS_OPTIONS = True
    DEFAULT_CSS = "StandIn { Input { width: 20; } Static { width: auto; margin: 0 1; } }"
    BINDINGS = [
        Binding("f6", "say('trusted')", "trust unsigned"),
        Binding("f7", "say('sheets')", "ask for shards", show=False),
        Binding("f8", "say('task')", "ask for a task", show=False),
        Binding("f9", "say('dialog')", "ask for a note", show=False),
    ]

    # The test gives it before a run.
    job: RunJob | None = None

    def __init__(self, id: str) -> None:
        super().__init__(id=id)
        self.shown: list[tuple[str, int | None, int]] = []
        self.done: list[str] = []
        self.came_back: list[tuple[RunEnding, StoryAct]] = []
        self.note = Input(placeholder="A note")
        self.words = Static("nothing shown yet")

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield self.note
            yield self.words
            yield Static("picture at the right")

    @property
    def just_typed(self) -> str:
        return "a note" if self.note.value else ""

    def show_task(self) -> None:
        facts = self.facts
        assert facts is not None
        self.shown.append((facts.phase, facts.version, facts.visit))
        target = self.task_state(RestoreTaskState).target
        self.words.update(f"{facts.here}, {facts.phase}, target {target}")
        self.bar = BarFacts(
            readiness=Readiness("3 files, 17 KB", "ready", blocks=False),
            button="Restore files",
            letter="r",
            folder_name="restored-files",
            place=facts.folder,
        )

    def go_on(self) -> None:
        self.done.append("go on")
        if self.job is not None:
            self.post_message(TaskScreen.RunAsked(self.job))

    def change_folder(self) -> None:
        self.done.append("change folder")

    def more_options(self) -> None:
        self.done.append("more options")

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        self.came_back.append((ending, act))

    def action_say(self, what: str) -> None:
        assert self.facts is not None
        if what == "trusted":
            self.facts.opened.allow_unsigned_pages(True)
            self.post_message(self.BackupChanged())
        elif what == "sheets":
            self.post_message(self.SheetsAsked(signing_key=True))
        elif what == "task":
            self.post_message(self.TaskAsked("rebuild"))
        else:
            self.desk.ask(PassphraseDialog("Type a note", "", twice=False), self.take_note)

    def take_note(self, note: str | None) -> None:
        self.done.append(f"note {note}")


@asynccontextmanager
async def stand_in(folder: Path, read: MadeUp) -> AsyncIterator[tuple[OpenBackupDesk, StandIn]]:
    panels = {"restore": StandIn}
    async with open_backup(folder, read=read, source=PAGES, panels=panels) as opened:
        yield opened, opened.screen.query_one(StandIn)


@on_the_desk
async def test_a_panel_hears_of_unlocking_and_of_another_version(tmp_path: Path) -> None:
    read = MadeUp(locked_snapshot(), open_snapshot())
    async with stand_in(tmp_path, read) as (opened, panel):
        # While it is locked the bar says so, and still shows where the task would save.
        await opened.wait_to_see("Unlock it first", "restored-files", "Restore files")
        assert not opened.sees("picture at the right")
        await opened.press("r")
        await opened.type_passphrase("words")
        await opened.wait_to_see("picture at the right", "backup 8d44f129, open, target latest")
        await opened.wait_to_see("3 files, 17 KB")
        assert opened.host.screen.focused is panel.note
        await opened.press("shift+tab", "up")
        await opened.wait_to_see("target specific_update")
        assert [shown[:2] for shown in panel.shown][-2:] == [("open", 2), ("open", 1)]
        assert panel.done == []


@on_the_desk
async def test_the_bar_and_the_keys_reach_the_panel(tmp_path: Path) -> None:
    async with stand_in(tmp_path, MadeUp(open_snapshot())) as (opened, panel):
        await opened.wait_to_see("3 files, 17 KB", "f6 trust unsigned")
        # Letters are for the field, until the focus is somewhere else.
        await opened.press("shift+tab")
        await opened.wait_to_see("w change folder", "m more options")
        await opened.press("r", "w", "m")
        await opened.click("Restore files")
        await opened.desk.until(lambda: len(panel.done) == 4, "what the panel did")
        assert panel.done == ["go on", "change folder", "more options", "go on"]
        # Another task has none of it.
        await opened.go_to("2", "add_files")
        await opened.press("r", "w", "m")
        assert not opened.sees("more options")
        assert len(panel.done) == 4


@on_the_desk
async def test_what_a_panel_asks_for_is_done(tmp_path: Path) -> None:
    unsigned = open_snapshot(signatures="missing", unsigned=True)
    async with stand_in(tmp_path, MadeUp(unsigned)) as (opened, panel):
        await opened.wait_to_see("picture at the right")
        await opened.press("f6")
        await opened.desk.until(lambda: opened.host.opened_backup.allow_unsigned, "the change")
        await opened.wait_to_see("picture at the right")
        await opened.press("f7")
        await opened.wait_to_see("Load signing-key shards", "enter choose")
        await opened.press("escape")
        await opened.back()
        await opened.press("f9")
        await opened.wait_to_see("Type a note")
        await opened.type("abc")
        await opened.press("enter")
        await opened.back()
        assert panel.done == ["note abc"]
        await opened.press("f8")
        await opened.desk.until(lambda: opened.task == "rebuild", "Rebuild")


@on_the_desk
async def test_what_was_typed_in_a_panel_is_named_before_quitting(tmp_path: Path) -> None:
    async with stand_in(tmp_path, MadeUp(open_snapshot())) as (opened, _panel):
        await opened.wait_to_see("picture at the right")
        await opened.type("x")
        # Also when another task is in front.
        await opened.press("shift+tab", "2")
        await opened.press("ctrl+c")
        await opened.wait_to_see("Quit and lose this?", "a note", "an opened backup")


@on_the_desk
async def test_the_way_on_after_a_run_reaches_the_panel_that_asked(tmp_path: Path) -> None:
    async with stand_in(tmp_path, MadeUp(open_snapshot())) as (opened, panel):
        await opened.wait_to_see("3 files, 17 KB")
        panel.job = _job(tmp_path)
        await opened.press("shift+tab", "r")
        await opened.wait_to_see("Create this backup?", "enter go")
        await opened.press("enter")
        await opened.wait_to_see("Only shards", "esc home")
        await opened.click("Only shards")
        await opened.back()
        await opened.desk.until(lambda: bool(panel.came_back), "the way back")
        [(ending, act)] = panel.came_back
        assert (ending.task_is_over, act) == (True, "only_sheets")
        # The backup is still open, and the task that the app made anew has it.
        await opened.wait_to_see("3 files, 17 KB")
        assert opened.tasks.restore.source_paths == list(PAGES.paths)


@on_the_desk
async def test_a_run_that_is_over_closes_the_backup(tmp_path: Path) -> None:
    async with stand_in(tmp_path, MadeUp(open_snapshot())) as (opened, panel):
        await opened.wait_to_see("3 files, 17 KB")
        panel.job = _job(tmp_path)
        await opened.press("shift+tab", "r")
        await opened.wait_to_see("Create this backup?", "enter go")
        await opened.press("enter")
        await opened.wait_to_see("Only shards", "esc home")
        await opened.press("escape")
        await opened.wait_to_see("backups that live on paper")
        assert opened.host.opened_backup.source is None
        assert opened.tasks.restore.source_paths == []
