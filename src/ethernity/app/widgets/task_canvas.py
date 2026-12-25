#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import asyncio
from functools import partial

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import var
from textual.widget import Widget
from textual.widgets import Static

from ethernity.app.widgets.action_bar import TaskActionBar
from ethernity.app.widgets.preview import WorkspacePreview
from ethernity.app.widgets.review_task import TaskReview
from ethernity.app.widgets.settings_form import SettingsForm
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.widgets.task_progress import TaskProgress
from ethernity.app.widgets.task_result import TaskResult
from ethernity.app.widgets.workbench import WorkbenchSteps, workbench_steps
from ethernity.app.widgets.workflow.controls import InlineNotice
from ethernity.app.workspaces.shell import TaskWorkspaces
from ethernity.app.workspaces.workspace_controls import BaseWorkspace
from ethernity.tasks.models import TaskValidation
from ethernity.tasks.presentation.models import InlineNoticePresentation, TaskPresentation
from ethernity.tasks.settings import SettingsTaskState

# The second press of a double Enter on Review can arrive just after the review is drawn.
_REVIEW_KEY_DELAY = 0.25


class TaskCanvas(Widget):
    """Coordinate the editor, independent preview and explicit review lifecycle."""

    active_step = var("files", init=False)

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id, classes="print-workspace")
        self._locked = False
        self._presentation: TaskPresentation | None = None
        self._rendered: tuple[object, ...] | None = None
        self._settings_form: SettingsForm | None = None
        self._last_editor: dict[str, Widget] = {}
        self._preview_origin: Widget | None = None
        self._issue: tuple[str, str, str] | None = None
        self.document: TaskReview | TaskProgress | TaskResult | None = None
        self._opened_review: TaskReview | None = None

    @property
    def editing_task(self) -> bool:
        return (
            self._presentation is not None
            and self._presentation.task_key != "settings"
            and self.document is None
        )

    @property
    def has_preview(self) -> bool:
        """Whether the task being edited has a result pane beside its form."""
        return (
            self.editing_task
            and self._presentation is not None
            and WorkspacePreview.supports(self._presentation.task_key)
        )

    @property
    def preview_open(self) -> bool:
        """Whether the preview has replaced the editor on a compact screen."""
        return not self.query_one("#workbench-body").display

    @property
    def review_opening(self) -> bool:
        """Whether the selected review appeared too recently to have been seen."""
        return isinstance(self.document, TaskReview) and self.document is not self._opened_review

    def select_step(self, key: str) -> None:
        if self._presentation is not None:
            keys = {step.key for step in workbench_steps(self._presentation)}
            if key in keys and key != "review":
                self.active_step = key

    def watch_active_step(self, section: str) -> None:
        strip = self.query_one("#workbench-steps", WorkbenchSteps)
        if strip.display:
            strip.highlight_section(section)

    def show_issue(self, message: str) -> None:
        self._issue = (
            (self._presentation.task_key, self.active_step, message)
            if message and self._presentation is not None
            else None
        )
        workflow = self._presentation.workflow if self._presentation is not None else None
        if workflow is not None:
            active = next(step for step in workflow.steps if step.key == self.active_step)
            if active.issue is not None and active.issue.message == message:
                message = ""
        self.query_one("#canvas-step-issue", InlineNotice).sync_presentation(
            InlineNoticePresentation(message, tone="error") if message else None
        )

    def compose(self) -> ComposeResult:
        with Horizontal(id="task-canvas-shell"):
            with Horizontal(id="workbench-body"):
                yield WorkbenchSteps(id="workbench-steps")
                with Vertical(id="workbench-editor"):
                    with Vertical(id="canvas-hero"):
                        yield Static("", id="canvas-title", markup=False)
                        yield InlineNotice(id="canvas-step-issue")
                    with Vertical(id="canvas-task-workspaces"):
                        yield TaskWorkspaces(id="task-workspaces")
                    yield Vertical(id="canvas-settings-workspace")
                    yield TaskActionBar(id="task-action-bar")
                    yield Vertical(id="workbench-document")
            yield WorkspacePreview(id="workspace-preview")

    def track_focus(self, control: Widget) -> str | None:
        """Resolve the editor once for both the section strip and the task draft."""
        if not self.editing_task or self._presentation is None:
            return None
        workspace = next(
            (node for node in control.ancestors if isinstance(node, BaseWorkspace)), None
        )
        if workspace is None or workspace.task_key != self._presentation.task_key:
            return None
        section = workspace.step_for_control(control)
        if section:
            self.active_step = section
            self._last_editor[workspace.task_key] = control
        return section

    def return_to_editor(self, *, origin: Widget | None = None) -> None:
        if self._presentation is None or self.document is not None:
            return
        previous = self._last_editor.get(self._presentation.task_key)
        for candidate in (origin, previous, self.query_one("#canvas-primary")):
            if (
                candidate is not None
                and candidate.is_attached
                and candidate.focusable
                and all(node.display for node in candidate.ancestors_with_self)
            ):
                candidate.focus()
                return

    def keep_focus_visible(self) -> None:
        focused = self.screen.focused
        if focused is not None and self in focused.ancestors:
            if not all(node.display for node in focused.ancestors_with_self):
                if self.editing_task:
                    self.return_to_editor()
            elif self.document is None:
                focused.scroll_visible(animate=False, immediate=True)

    def toggle_preview(self) -> None:
        if not self.has_preview:
            return
        preview = self.query_one(WorkspacePreview)
        if self.preview_open or preview.has_focus_within:
            self.close_preview()
            self.call_after_refresh(self.return_to_editor, origin=self._preview_origin)
            self._preview_origin = None
            return
        focused = self.screen.focused
        self._preview_origin = (
            focused
            if focused and self in focused.ancestors and focused.id != "toggle-preview"
            else None
        )
        if self.screen.has_class("-ethernity-narrow"):
            self.query_one("#workbench-body").display = False
            preview.display = True
        preview.focus_content()

    def close_preview(self) -> None:
        if self.preview_open:
            self.query_one("#workbench-body").display = True
            self.query_one(WorkspacePreview).styles.display = None

    def sync_viewport(self) -> None:
        if not self.screen.has_class("-ethernity-narrow"):
            self.close_preview()
        if self.editing_task and self._presentation is not None:
            self._sync_steps()

    def _sync_steps(self) -> None:
        strip = self.query_one("#workbench-steps", WorkbenchSteps)
        if strip.display and self._presentation is not None:
            strip.sync(workbench_steps(self._presentation), self.active_step, locked=self._locked)

    def present_document(self, document: TaskReview | TaskProgress | TaskResult) -> None:
        """Select the live view immediately; mount it on this widget's message queue."""
        if self.document is not None:
            self.document.display = False
        self.document = document
        self._sync_document_layout()
        self.call_later(self._mount_document, document)

    async def close_document(self) -> None:
        if self.document is not None:
            self.document.display = False
        self.document = None
        closed = asyncio.Event()
        if self.call_later(self._mount_document, None, closed):
            await closed.wait()
        self._sync_document_layout()

    def action_back(self) -> None:
        """Escape also works when focus has moved to the top navigation."""
        if self.preview_open:
            self.toggle_preview()
        elif isinstance(self.document, TaskReview):
            self.document.action_cancel()
        elif isinstance(self.document, TaskProgress):
            self.document.action_request_cancel()
        elif isinstance(self.document, TaskResult):
            self.document.action_close()

    async def _mount_document(
        self,
        document: TaskReview | TaskProgress | TaskResult | None,
        completed: asyncio.Event | None = None,
    ) -> None:
        # Progress may finish before its view mounts. Only the latest state may
        # take focus. All mount/removal work uses this widget's queue so leaving
        # review cannot prune a view while its children are still mounting.
        try:
            if self.document is not document:
                return
            host = self.query_one("#workbench-document")
            await host.remove_children()
            if document is not None and self.document is document:
                await host.mount(document)
                if self.document is document and not self.screen.disabled:
                    document.focus_default()
                if isinstance(document, TaskReview):
                    self.call_after_refresh(
                        self.set_timer, _REVIEW_KEY_DELAY, partial(self._finish_opening, document)
                    )
        finally:
            if completed is not None:
                completed.set()

    def _finish_opening(self, review: TaskReview) -> None:
        if self.document is review:
            self._opened_review = review

    def _sync_document_layout(self) -> None:
        """Change only pane visibility. A canvas class change restyles every cached form."""
        self.close_preview()
        task = self.editing_task
        settings = not task and self.document is None
        self.query_one("#workbench-editor").styles.padding = 0 if settings else None
        self.query_one("#workbench-document").display = self.document is not None
        self.query_one("#canvas-hero").display = task
        self.query_one("#canvas-task-workspaces").display = task
        self.query_one("#canvas-settings-workspace").display = settings
        self.query_one(TaskActionBar).display = task
        self.query_one(WorkspacePreview).styles.display = None if self.has_preview else "none"
        self.query_one("#workbench-steps").styles.display = None if task else "none"
        if task:
            self._sync_steps()

    async def prepare_task(self, presentation: TaskPresentation) -> None:
        """Finish mounting controls before applying state or moving focus."""
        if presentation.task_key == "settings":
            if self._settings_form is None:
                self._settings_form = SettingsForm(id="settings-form-widget")
                await self.query_one("#canvas-settings-workspace").mount(self._settings_form)
        else:
            await self.query_one(TaskWorkspaces).prepare(presentation)

    def update_task(
        self,
        *,
        task_key: str,
        title: str,
        validation: TaskValidation,
        presentation: TaskPresentation,
        internals_visible: bool,
        running: bool,
        running_label: str | None,
        preparing: bool = False,
    ) -> None:
        frame = (
            presentation,
            validation,
            internals_visible,
            running,
            running_label,
            preparing,
            self.document,
        )
        if frame == self._rendered:
            return
        self._rendered = frame
        switched = self._presentation is None or self._presentation.task_key != task_key
        if switched:
            self.close_preview()
            self._preview_origin = None
        is_settings = task_key == "settings"
        if presentation.workflow is not None:
            self.active_step = presentation.workflow.active_step
        elif switched:
            self.active_step = "files" if task_key == "backup" else task_key
        self._presentation = presentation
        issue = self._issue
        self.show_issue(
            issue[2]
            if issue is not None
            and issue[:2] == (task_key, self.active_step)
            and any(item.message == issue[2] for item in validation.issues)
            else ""
        )
        self._locked = running or preparing
        action_bar = self.query_one(TaskActionBar)
        action_bar.update_actions(
            primary_label=presentation.primary_action.label,
            # Review also explains missing fields. Only locks and invalid drafts prevent it.
            primary_enabled=not preparing
            and (presentation.workflow is None or presentation.primary_action.enabled),
            compact=is_settings,
            internals_visible=internals_visible and presentation.diagnostics_available,
            preview=WorkspacePreview.supports(task_key),
            running=running,
            running_label=running_label,
        )
        update_static_text(self.query_one("#canvas-title", Static), "" if is_settings else title)
        if switched:
            self._sync_document_layout()
        if self._settings_form is not None:
            self._settings_form.disabled = running
        if is_settings:
            self.query_one(SettingsForm).update_statuses(validation)
        else:
            self.query_one(TaskWorkspaces).update_presentation(presentation)
            if not switched and self.editing_task:
                self._sync_steps()

    def update_settings_values(self, settings: SettingsTaskState) -> None:
        self.query_one(SettingsForm).update_values(
            settings,
            write_locked=self._locked,
        )
