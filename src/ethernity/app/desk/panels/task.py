"""What a task on an opened backup is built on: its panel, and the bar below all of them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Generic, Literal, TypeVar

from textual import on, work
from textual.containers import Vertical
from textual.message import Message
from textual.reactive import Initialize, var
from textual.worker import Worker

from ethernity.app.desk.execution.attempt import Attempt
from ethernity.app.desk.execution.endings import StoryAct
from ethernity.app.desk.execution.job import RunJob
from ethernity.app.desk.execution.outcome import RunEnding
from ethernity.app.desk.file_rows import FolderListing, list_folder
from ethernity.app.desk.opening.backup_files import (
    describe_backup_files,
    mark_backup_files,
    signatures_in,
    source_from_files,
)
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    OpenBackup,
    OpenBackupSnapshot,
    OpenTask,
)
from ethernity.app.desk.readiness import Readiness
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.app.desk.widgets.controls import ValueRow
from ethernity.app.desk.widgets.dialogs import DeskDialog, OptionsDialog, ReviewRequest
from ethernity.app.desk.widgets.parts import BarButton
from ethernity.app.desk.widgets.paste import PasteDialog
from ethernity.app.desk.widgets.picker import Picker
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.shared.issues import JobIssue

_Request = TypeVar("_Request")
_Answer = TypeVar("_Answer")
_Check = TypeVar("_Check")

# The groups of the workers of a panel that end with a change of the task or of the opened backup.
_CHANGES = ("choose", "files", "option")


if TYPE_CHECKING:
    from ethernity.app.desk.screens.opened import OpenDesk


class OpenedPanel(Vertical, Generic[_Request]):
    """The active tab reads the opened backup and writes directly to its review bar."""

    desk: OpenDesk

    REVIEW_LABEL: ClassVar[str] = "Review pages"
    NEEDS_COUNT: ClassVar[bool] = False
    # What stands beside the question of the options.
    OPTIONS_NOTE: ClassVar[str] = "most backups need none of these"

    class BackupChanged(Message):
        """The panel changed something in ``self.desk.opened``, which may have to be read again."""

    class ChangesStored(Message):
        """Nothing that the user changed is on its way into the task any more."""

    class SheetsAsked(Message):
        """The user wants to load recovery sheets of this backup."""

    class TaskAsked(Message):
        """Another task of this backup shall come to the front."""

        def __init__(self, task: OpenTask) -> None:
            super().__init__()
            self.task = task

    def __init__(self, id: str | None = None, *, classes: str | None = None) -> None:
        super().__init__(id=id, classes=classes)
        self._options: OptionsDialog | None = None
        # What the look at the folder was for.
        self._looked_at: tuple[Hashable, int] | None = None
        self._review = ReviewRequest()

    @property
    def is_changing(self) -> bool:
        """Whether something that the user changed is still on its way into the task."""

        changes = (each for each in self.workers if each.node is self and each.group in _CHANGES)
        return any(not (change.is_finished or change.is_cancelled) for change in changes)

    request: var[_Request] = var(
        Initialize(lambda panel: panel.current_request()), init=False, always_update=True
    )

    def current_request(self) -> _Request:
        raise NotImplementedError

    @contextmanager
    def edit(self) -> Iterator[_Request]:
        """Publish one edit, even when it changes several fields of the job."""
        yield self.request
        if self.desk.tab == self.id:
            self.mutate_reactive(OpenedPanel.request)

    def on_mount(self) -> None:
        # A panel's watch_request invalidates stale results before these watchers run.
        self.watch(self, "request", self.show_bar, init=False)
        self.watch(self, "request", self.review_again, init=False)

    def show_bar(self) -> None:
        """Show the current actions without starting any more work."""

    def change_folder(self) -> None:
        """The user wants to save somewhere else. Offered while the bar has a folder."""

    def option_rows(self) -> tuple[ChoiceRow, ...]:
        """The options that few people need, as they are now."""

        return ()

    def step_option(self, key: str, step: int) -> JobIssue | None:
        """Change the option with this key to the value after it (1) or before it (-1)."""

    def ask_option(self, key: str) -> DeskDialog[tuple[Path, ...]]:
        """Choose the backup or a separate file with its signatures."""

        folder = self.desk.folder
        if key == "signatures":
            source = self.desk.opened.source
            return Picker(
                "Read the signatures from",
                takes="files",
                start=folder,
                chosen=(source.signature_text or source.signature_codes) if source else None,
                nothing="The backup",
            )
        assert key == "source"
        return Picker(
            "Read the backup from",
            several=True,
            start=folder,
            nothing="Type its text",
            read_folder=list_backups,
            describe=describe_backup_files,
        )

    def store_option(self, key: str, paths: tuple[Path, ...]) -> JobIssue | None:
        """Without a file, take signatures from the backup or let the user paste the backup."""

        opened = self.desk.opened
        if key == "signatures":
            self.take_signatures(opened, paths)
        elif paths:
            self.read_from(opened, paths)
        else:
            text = opened.source.text if opened.source is not None else None
            self.app.push_screen(PasteDialog(text or ""), partial(self._take_text, opened))
        return None

    @property
    def _readiness(self) -> Readiness | None:
        """What the current choices and checks allow. None while awaiting a folder check."""

        return None

    async def last_look(self) -> RunJob | None:
        """Look once more at the disk, and make the job. None when that shows a reason not to.

        A change of the task starts it anew. So what it takes from the task at its start is what
        is on screen when the last look opens.
        """

    def go_on_after(self, ending: RunEnding, act: StoryAct) -> None:
        """Go on after the run that this panel asked for. ``act`` is what the user chose there."""

    # For the panel to use

    @on(ValueRow.Changed)
    def change_choice(self, event: ValueRow.Changed) -> None:
        """A choice in the panel takes the same step as in its options dialog."""
        event.stop()
        issue = self.step_option(event.choice.key, event.step)
        if issue is not None:
            self.desk.tell(issue.message)

    def more_options(self) -> None:
        """Open the options. A second key can arrive before the first one has opened its own."""

        if not self.screen.is_active:
            return
        self._options = OptionsDialog(
            "More options",
            self.OPTIONS_NOTE,
            rows=self.option_rows,
            step=self.step_option,
            ask=self.ask_option,
            store=self.store_option,
        )
        self.desk.ask(self._options, self._forget_options)

    def look_at_folder(
        self,
        wanted: Hashable,
        look: Callable[[], _Answer],
        take: Callable[[_Answer | None], None],
    ) -> None:
        """Check once per destination and visit."""
        key = wanted, self.desk.visit
        if key != self._looked_at:
            self._looked_at = key
            take(None)
            self._check_folder(look, take)

    @work(group="folder", exclusive=True, description="Look at the folder to save in")
    async def _check_folder(
        self, look: Callable[[], _Answer], take: Callable[[_Answer], None]
    ) -> None:
        take(await ExecutionControl().run_in_thread(look))

    def _review_when(self, ready: Readiness | None) -> Literal["now", "later", "no"]:
        """Add files and Replace need a count. Rebuild can proceed while counting."""

        if ready is None:
            return "later"
        if ready.blocks:
            return "no"
        return "later" if self.NEEDS_COUNT and ready.kind == "counting" else "now"

    def action_button(self, ready: Readiness | None) -> BarButton:
        if ready is not None and ready.way_out is not None:
            return BarButton(ready.way_out.label, "w", self.change_folder)
        when = self._review_when(ready)
        if when == "now":
            return BarButton(self.REVIEW_LABEL, "r", self.ask_for_review)
        if when == "later" and ready is not None:
            return BarButton("Counting pages")
        return BarButton(self.REVIEW_LABEL)

    def show_actions(
        self,
        ready: Readiness | None,
        *,
        folder_name: str,
        place: Path | None,
        options: tuple[ChoiceRow, ...],
        refusal: str = "",
        button: BarButton | None = None,
    ) -> None:
        if self.desk.tab == self.id:
            self.desk.show_actions(
                ready, button or self.action_button(ready), folder_name, place, options, refusal
            )

    def ask_for_review(self) -> None:
        """The user wants to go on to the last look. A second press changes nothing."""

        if self.desk.tab == self.id and self._review.ask():
            self.review_again()

    def review_again(self) -> None:
        """Call this at the end of each change. An answer that was asked for goes with it.

        What the user changes after the press is in the last look. When something has to be done
        first, the press is forgotten, and the bar says what it is. Before a worker of ``_CHANGES``
        has ended there is no last look.
        """

        if not self._review.pending or self.desk.tab != self.id:
            return
        when = "later" if self.is_changing else self._review_when(self._readiness)
        if when == "now":
            self._look_and_go_on(self.desk.opened.snapshot)
        elif when == "later":
            self.workers.cancel_group(self, "approve")
        else:
            self.cancel_review()

    def _current_review(self, snapshot: OpenBackupSnapshot | None) -> bool:
        return (
            self._review.pending
            and self.desk.tab == self.id
            and self.desk.opened.snapshot is snapshot
            and not self.is_changing
        )

    async def look_once_more(
        self,
        check_folder: Callable[[], _Check],
        take_folder: Callable[[_Check], None],
        look: Callable[[], _Answer],
    ) -> _Answer | None:
        """Recheck the destination and read the pages only if the task can still proceed.

        A look that is given up keeps the turn until its thread has ended.
        None when it fails, for example because their drive was unplugged. The user is told.
        """

        snapshot = self.desk.opened.snapshot
        control = ExecutionControl()
        checked = await control.run_in_thread(check_folder)
        if not self._current_review(snapshot):
            return None
        take_folder(checked)
        if self._review_when(self._readiness) != "now":
            return None
        found = None
        with Attempt() as attempt:
            async with self.desk.opened.turn:
                found = await control.run_in_thread(look)
        if attempt.error is not None and self._current_review(snapshot):
            self.desk.tell("The pages can't be read. Is their drive still connected?")
        return found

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
            self.desk.tell(found.issue.message)
            return
        opened.use_signatures(text=found.text, codes=found.codes)
        self.post_message(self.BackupChanged())

    # How it works

    def activate(self, *, resumed: bool = False) -> None:
        """The desk has attached the current backup to this tab's request."""
        if resumed:
            self._review.resume()
        self.request = self.current_request()
        if self._options is not None:
            self._options.rows = self.option_rows()

    def _forget_options(self, _answer: None) -> None:
        self._options = None

    @on(Worker.StateChanged)
    def wait_for_change(self, event: Worker.StateChanged) -> None:
        if event.worker.group in _CHANGES:
            self.review_again()
            if not self.is_changing:
                self.post_message(self.ChangesStored())

    def cancel_review(self) -> None:
        if self._review.pending:
            self.workers.cancel_group(self, "approve")
        self._review.cancel()

    @work(group="approve", exclusive=True, description="Look once more before the last look")
    async def _look_and_go_on(self, snapshot: OpenBackupSnapshot | None) -> None:
        job = await self.last_look()
        if not self._current_review(snapshot):
            # What was looked at is not what the user wants. It is looked at again after that.
            return
        if job is None or self._review_when(self._readiness) != "now":
            self._review.cancel()
        else:
            self._review.submit(self, job)


def list_backups(folder: Path, *, adding_to: tuple[Path, ...] | None = None) -> FolderListing:
    """When adding pages, only scans that aren't already loaded are available."""

    return mark_backup_files(list_folder(folder), adding_to or (), only_scans=adding_to is not None)


__all__ = ["OpenedPanel", "list_backups"]
