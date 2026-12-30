"""Live print requests for Replace and Rebuild."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Generic, TypeVar

from textual import on, work
from textual.reactive import Initialize, var

from ethernity.app.desk.opening.open_backup import OpenBackupSnapshot
from ethernity.app.desk.panels.rebuild_facts import RebuildCount
from ethernity.app.desk.panels.replace_facts import CountedSheets
from ethernity.app.desk.panels.task import TaskPanel
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.widgets.print_preview import PrintPreview
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.shared.issues import TaskIssue

_Request = TypeVar("_Request", RebuildRequest, ReplacementRecoveryRequest)
_Count = TypeVar("_Count", RebuildCount, CountedSheets)


class PrintPanel(TaskPanel, Generic[_Request, _Count]):
    """The request belongs to the desk. A worker owns only its result.

    Editing the request can start work. Receiving a result never starts another count
    or folder check. Only a different page layout invalidates the displayed preview.
    """

    def current_request(self) -> _Request:
        raise NotImplementedError

    request: var[_Request] = var(
        Initialize(lambda panel: panel.current_request()), init=False, always_update=True
    )
    count: var[_Count | None] = var(None, init=False)
    folder_issue: var[TaskIssue | None] = var(None, init=False)
    layout_key: var[object] = var(None, init=False)

    def on_mount(self) -> None:
        # Request watchers run synchronously, before a queued review can read an old count.
        for source in ("request", "count", "folder_issue"):
            self.watch(self, source, self.show_bar, init=False)
        self.watch(self, "request", self.review_again, init=False)
        if self.NEEDS_COUNT:
            self.watch(self, "count", self.review_again, init=False)
        self.watch(self, "layout_key", self.show_preview, init=False)
        self.watch(self, "count", self.show_preview, init=False)

    def show_task(self) -> None:
        self.request = self.current_request()

    def show_preview(self) -> None:
        raise NotImplementedError

    @contextmanager
    def edit(self) -> Iterator[_Request]:
        """Publish one edit, even when it changes several fields of the job."""
        yield self.request
        self.mutate_reactive(PrintPanel.request)

    @on(PrintPreview.Step)
    def change_print(self, event: PrintPreview.Step) -> None:
        with self.edit() as state:
            step_print_choice(state, self.desk.tasks.settings, event.field, event.step)

    def save_in(self, paths: tuple[Path, ...] | None) -> None:
        if paths:
            with self.edit() as state:
                state.output_dir = paths[0]

    def take_folder_issue(self, issue: TaskIssue | None) -> None:
        self.folder_issue = issue

    def watch_layout_key(self) -> None:
        # Only a usable backup supplies a layout. Invalidate the previous result
        # synchronously so even an immediately queued review sees the new layout.
        snapshot = self.desk.opened.snapshot
        assert snapshot is not None
        self.set_reactive(PrintPanel.count, None)
        self._measure(self.request.model_copy(), snapshot)

    @work(group="count", exclusive=True, description="Count the pages")
    async def _measure(self, state: _Request, snapshot: OpenBackupSnapshot) -> None:
        result = await self.count_pages(state, snapshot)
        if result.can_be_tried_again:
            # A missing file may be back on the next visit. Don't retry in a loop.
            self.set_reactive(PrintPanel.layout_key, None)
        self.count = result

    async def count_pages(self, state: _Request, snapshot: OpenBackupSnapshot) -> _Count:
        raise NotImplementedError
