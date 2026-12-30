"""How a task joins the opened backup. The panel here belongs to the test.

It does everything that a panel can: it shows what it is given, asks for each thing that it can't do
itself, has keys, a field to type in and a dialog, and starts a run.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest import mock

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import Input, Static

from ethernity.app.desk.execution.endings import StoryAct, StoryButton
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.panels.task import TaskPanel
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.widgets.dialogs import PassphraseDialog
from ethernity.app.desk.widgets.parts import BarButton
from ethernity.jobs.restore import service as restore_job
from ethernity.jobs.shared.backup_facts import BackupResult
from ethernity.jobs.shared.documents import CreatedDocument
from tests.support.desk import on_the_desk, some_records
from tests.support.new_place_tasks import made_up_restore
from tests.support.opened_backup import (
    MadeUp,
    OpenedBackup,
    locked_snapshot,
    open_backup,
    open_snapshot,
)
from tests.support.runs import OtherStories, backup_job, held_backup

PAPER = Path("/visual-fixtures/restored-files/notes.txt")
PAGES = BackupSource("folder", (Path("/visual-fixtures/backup-8d44f129"),))


def _job(folder: Path) -> RunJob:
    """A job of Restore with the words of a backup. It ends with a way on."""
    job = backup_job(held_backup(some_records(folder)))
    assert isinstance(job.stories, OtherStories)
    buttons = (StoryButton("open_pdfs", "Open the PDFs"), StoryButton("only_sheets", "Only shards"))
    stories = replace(job.stories, ends={"buttons": buttons})
    return replace(job, task="restore", state=restore_job.RestoreRequest(), stories=stories)


class StandIn(TaskPanel):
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

    def show_inputs(self) -> None:
        desk = self.desk
        self.shown.append((desk.opened.phase, desk.source_panel._versions.chosen, desk.visit))
        target = desk.tasks.restore.target
        self.words.update(f"{desk.here}, {desk.opened.phase}, target {target}")

    def show_bar(self) -> None:
        self.show_actions(
            options=(),
            ready=Readiness("3 files, 17 KB", "ready", blocks=False),
            button=BarButton("Restore files", "r", self.go_on),
            folder_name="restored-files",
            place=self.desk.folder,
        )

    def go_on(self) -> None:
        self.done.append("go on")
        if self.job is not None and self._review.ask():
            self._review.submit(self, self.job)

    def change_folder(self) -> None:
        self.done.append("change folder")

    def more_options(self) -> None:
        self.done.append("more options")

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        self.came_back.append((ending, act))

    def action_say(self, what: str) -> None:
        if what == "trusted":
            self.desk.opened.allow_unsigned_pages(True)
            self.post_message(self.BackupChanged())
        elif what == "sheets":
            self.post_message(self.SheetsAsked())
        elif what == "task":
            self.post_message(self.TaskAsked("rebuild"))
        else:
            self.desk.ask(PassphraseDialog("Type a note", "", twice=False), self.take_note)

    def take_note(self, note: str | None) -> None:
        self.done.append(f"note {note}")


@asynccontextmanager
async def stand_in(folder: Path, read: MadeUp) -> AsyncIterator[tuple[OpenedBackup, StandIn]]:
    panels = {"restore": StandIn}
    restored = mock.Mock(
        spec=BackupResult,
        qr_path=PAPER,
        output_paths=(PAPER,),
        documents=(CreatedDocument(PAPER, "backup", 1),),
        recovery_check_paths=(),
        doc_hash=None,
    )
    with made_up_restore(lambda _state: restored):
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
        await opened.wait_to_see("Load shards", "enter choose")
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
async def test_switching_tabs_before_delivery_discards_the_old_review(tmp_path: Path) -> None:
    async with stand_in(tmp_path, MadeUp(open_snapshot())) as (opened, panel):
        await opened.wait_to_see("3 files, 17 KB")
        panel.job = _job(tmp_path)
        panel.go_on()
        opened.screen.tab = "add_files"
        await opened.desk.settle()
        assert opened.task == "add_files"

        await opened.go_to("1", "restore")
        panel.go_on()
        await opened.wait_to_see("Create this backup?", "enter go")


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
