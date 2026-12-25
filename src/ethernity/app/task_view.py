# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import partial
from typing import cast

from textual.binding import Binding
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Button, Collapsible, Label, ListView
from textual.worker import Worker, get_current_worker

from ethernity.app.app_context import EthernityAppContext
from ethernity.app.app_types import UnlockTaskState
from ethernity.app.backup_context import BACKUP_TASKS, LoadedBackupContext
from ethernity.app.desktop_session import DesktopDriver
from ethernity.app.execution import (
    ExecutionOutcome,
    ReviewedTask,
    execution_failure_section,
)
from ethernity.app.navigation import (
    DIRECT_NAV_TASKS,
    MANAGE_TASKS,
    SIDEBAR_TASKS,
    NavTaskState,
    app_version_label,
    blocker_focus_selector,
    issue_focus_selector,
    run_directional_widget_binding,
    sync_nav_active,
    workspace_focus_selector,
)
from ethernity.app.operation_progress import OperationProgress
from ethernity.app.screens.confirm_action import ConfirmActionScreen
from ethernity.app.screens.diagnostics import DiagnosticsScreen
from ethernity.app.task_catalog import (
    TASK_ORDER,
    TASK_TITLES,
    execute_label,
    review_label,
)
from ethernity.app.widgets.preview import WorkspacePreview
from ethernity.app.widgets.review_task import ReviewEditRequest, TaskReview
from ethernity.app.widgets.settings_form import SettingsForm
from ethernity.app.widgets.static_text import update_static_text
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.app.widgets.task_progress import TaskProgress
from ethernity.app.widgets.task_result import TaskResult
from ethernity.app.workflow_presenter import (
    is_document_task,
    step_for_section,
)
from ethernity.app.workflow_registry import build_document_workflow, workflow_definition
from ethernity.app.workflow_state import WorkflowUiState
from ethernity.app.workspaces.document import DocumentWorkspace
from ethernity.app.workspaces.workspace_controls import BaseWorkspace
from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.models import TaskDiagnostics, TaskIssue, TaskValidation
from ethernity.tasks.presentation.builder import build_task_presentation
from ethernity.tasks.presentation.models import TaskPresentation
from ethernity.tasks.restore import InspectionKey, RestoreTaskState
from ethernity.tasks.source_assessment import SourceAssessableTaskState, SourceAssessmentRequest
from ethernity.tasks.task_types import TaskKey, TaskState


@dataclass(frozen=True, slots=True, repr=False)
class _TaskView:
    """All consumers share the same source revision, including navigation and preview."""

    validation: TaskValidation
    presentation: TaskPresentation
    backup_context: LoadedBackupContext | None
    inspection_key: InspectionKey | None


_TASK_ACTIVITY_LABELS: dict[TaskKey, str] = {
    "backup": "backup",
    "restore": "restore",
    "add_files": "backup update",
    "rebuild": "backup rebuild",
    "replace_recovery_docs": "recovery-sheet replacement",
    "kit": "offline recovery kit",
    "settings": "settings save",
}
_REVIEW_TITLES: dict[TaskKey, str] = {
    "backup": "Review backup",
    "restore": "Review file restore",
    "add_files": "Review backup update",
    "rebuild": "Review backup rebuild",
    "replace_recovery_docs": "Review replacement sheets",
    "kit": "Review offline recovery kit",
    "settings": "Review settings",
}
_RUNNING_LABELS: dict[TaskKey, str] = {
    "backup": "Backup in progress",
    "restore": "Restore in progress",
    "add_files": "Update in progress",
    "rebuild": "Rebuild in progress",
    "replace_recovery_docs": "Replacement in progress",
    "kit": "Kit in progress",
    "settings": "Save in progress",
}


def _return_step_for_section(task: TaskKey, section: str) -> str | None:
    if task == "replace_recovery_docs" and section == "signature":
        # Signing-key recovery is auxiliary to the nearest recovery decision.
        return "recovery"
    return step_for_section(task, section)


class TaskViewActions(EthernityAppContext):
    """Navigation, refresh, review, diagnostics, and execution behavior."""

    # Textual binds this key to the same action as q, which may ask before quitting.
    BINDINGS = [
        Binding(
            "ctrl+q",
            "quit_now",
            "Quit",
            tooltip="Quit the app and return to the command prompt.",
            show=False,
            priority=True,
        )
    ]

    _highlighted_task: TaskKey | None = None
    _last_validation: dict[TaskKey, TaskValidation]
    _building_diagnostics: bool = False
    _review_worker: Worker[object] | None = None
    _cancelling_review: bool = False

    async def action_primary(self) -> None:
        await self.action_review()

    async def _select_workbench_step(self, key: str) -> None:
        if self.running_task is not None or self._preparing_review_task is not None:
            return
        if key == "review":
            await self.action_review()
            return
        self._commit_form_inputs()
        await self._close_task_document()
        canvas = self.query_one(TaskCanvas)
        canvas.select_step(key)
        self._focus_active_task(self.active_task)

    async def action_review(self) -> None:
        if self._desktop_shutdown_requested:
            return
        self._review_edit_task = None
        if self.screen is not self.screen_stack[0]:
            self.notify("Close the current dialog before reviewing.", severity="warning")
            return
        self._commit_form_inputs()
        if self._review_busy():
            return
        # Closing a document or locking the form drops focus, so remember it first.
        origin = self.screen.focused
        await self._close_task_document()
        self.query_one(TaskCanvas).close_preview()
        if self.active_task == "settings":
            self._close_nav_menu(refresh=False)
            self.notify("Settings save automatically.")
            return

        task = self.active_task
        state = self._current_state()
        ui_state = self.workflow_ui_states.get(task)
        if ui_state is not None and ui_state.has_invalid_draft():
            await self._focus_invalid_review_draft(task, ui_state)
            return
        self._preparing_review_task = task
        # Locking the focused control would move focus, and the next key, to a button beside it.
        self.screen.set_focus(None)
        self.refresh_task_view()
        # Input must be handled while this runs, not queued for the review that follows.
        self.run_worker(
            partial(self._open_review, task, state, ui_state, origin),
            group="review-preparation",
            # The default description is the text of the task state, including its passphrase.
            description=f"Prepare the {task} review",
            exclusive=True,
        )

    async def _open_review(
        self,
        task: TaskKey,
        state: TaskState,
        ui_state: WorkflowUiState | None,
        origin: Widget | None,
    ) -> None:
        self._review_worker = get_current_worker()
        capture = await self._prepare_review_capture(task, state, ui_state, origin)
        if capture is None:
            return
        validation, reviewed_task = capture
        if not validation.ready:
            await self._focus_review_problems(task, validation)
            return
        assert reviewed_task is not None
        await self._present_execution_review(reviewed_task)

    def _cancel_review_preparation(self) -> None:
        """Stop preparing. The form stays locked until the current step has stopped."""
        if self._review_worker is None or self._cancelling_review:
            return
        self._cancelling_review = True
        self._review_worker.cancel()
        self.refresh_task_view()

    def _review_pending(self) -> bool:
        """Whether a requested review is being prepared or has only just appeared."""
        if self.screen is not self.screen_stack[0]:
            return False
        # Every key asks this, so find the canvas by its ID instead of walking the screen.
        canvas = self.query_one_optional("#task-canvas", TaskCanvas)
        return self._preparing_review_task is not None or (
            canvas is not None and canvas.review_opening
        )

    async def _prepare_review_capture(
        self,
        task: TaskKey,
        state: TaskState,
        ui_state: WorkflowUiState | None,
        origin: Widget | None,
    ) -> tuple[TaskValidation, ReviewedTask | None] | None:
        capture = None
        preparation_error: OSError | RuntimeError | ValueError | None = None
        try:
            if ui_state is not None and ui_state.is_touched("source"):
                await self.source_assessment_controller.ensure_current(task)
            capture = await self._capture_review(task, state)
        except (OSError, RuntimeError, ValueError) as error:
            preparation_error = error
        except asyncio.CancelledError:
            if not self._cancelling_review:
                # The app is closing.
                raise
        finally:
            self._preparing_review_task = None
            self._review_worker = None
            self._cancelling_review = False
            if self._desktop_shutdown_requested:
                self._finish_desktop_shutdown()

        if self._desktop_shutdown_requested:
            return None
        if capture is not None and (capture[0].ready or not is_document_task(task)):
            # Without a review the view refreshes on the way back to the form. Invalid
            # documents refresh once, after selecting the issue's section.
            self.refresh_task_view()
        if preparation_error is not None:
            self.notify(
                f"Ethernity could not prepare the review: {preparation_error}",
                severity="error",
                markup=False,
            )
        if capture is None or self.screen is not self.screen_stack[0]:
            await self._return_without_review(task, origin)
            return None
        return capture

    async def _return_without_review(self, task: TaskKey, origin: Widget | None) -> None:
        # Unlock the form and its review button before one of them takes focus.
        await self._refresh_view(task, self._state_for_task(task))
        if self.active_task == task:
            self.call_after_refresh(self.query_one(TaskCanvas).return_to_editor, origin=origin)

    @staticmethod
    async def _capture_review(
        task: TaskKey, state: TaskState
    ) -> tuple[TaskValidation, ReviewedTask | None]:
        """Read the inputs in a thread. Cancelling waits until that thread has stopped."""
        control = ExecutionControl()
        prepare_review = getattr(state, "prepare_review", None)
        if callable(prepare_review):
            await control.run_in_thread(partial(prepare_review, force=True))
        validation = await control.run_in_thread(state.validate_task)
        if not validation.ready:
            return validation, None
        return validation, await control.run_in_thread(partial(ReviewedTask.capture, task, state))

    async def _focus_invalid_review_draft(self, task: TaskKey, ui_state: WorkflowUiState) -> None:
        invalid_step = next(
            step_key for step_key in ui_state.step_keys if ui_state.has_invalid_draft(step_key)
        )
        ui_state.activate(invalid_step)
        ui_state.touch(invalid_step)
        ui_state.mark_review_attempted()
        await self._refresh_view(task, self._current_state())
        self.call_after_refresh(self._focus_section_input, task, invalid_step)
        return

    def _review_busy(self) -> bool:
        if self.running_task is not None:
            task_label = _TASK_ACTIVITY_LABELS[self.running_task]
            self.notify(f"The {task_label} task is still running.")
            return True
        preparing_task = self._preparing_review_task
        if preparing_task is not None:
            task_label = _TASK_ACTIVITY_LABELS[preparing_task]
            self.notify(f"Ethernity is preparing the {task_label} review.")
            return True
        return False

    async def _focus_review_problems(self, task: TaskKey, validation: TaskValidation) -> None:
        first_issue = next(
            (issue for issue in validation.issues if issue.severity == "error"),
            None,
        )
        if is_document_task(task):
            ui_state = self.workflow_ui_states[task]
            ui_state.mark_review_attempted()
            if first_issue is not None:
                step_key = step_for_section(task, first_issue.section)
                if step_key is not None:
                    ui_state.activate(step_key)
            await self._refresh_view(task, self._current_state())
            if self.active_task != task:
                return
        self.call_after_refresh(self._focus_issue, first_issue)
        if first_issue is not None and task == "backup":
            self.query_one(TaskCanvas).show_issue(first_issue.message)
        elif first_issue is not None and not is_document_task(task):
            self.notify(first_issue.message, severity="warning", markup=False)
        return

    async def _present_execution_review(self, reviewed_task: ReviewedTask) -> None:
        self._close_nav_menu(restore_focus=False)
        self._last_reviewed_task = reviewed_task
        self.query_one(TaskCanvas).present_document(
            TaskReview(
                title=_REVIEW_TITLES[reviewed_task.task],
                validation=reviewed_task.validation,
                preview=reviewed_task.preview,
                plan=reviewed_task.plan,
                execute_label=execute_label(reviewed_task.task),
                review_details=reviewed_task.review_details,
            )
        )

    async def on_task_review_decided(self, event: TaskReview.Decided) -> None:
        event.stop()
        canvas = self.query_one(TaskCanvas)
        if event.review is not canvas.document or self._desktop_shutdown_requested:
            return
        reviewed = self._last_reviewed_task
        # An edit moves focus itself, to the control for the chosen section.
        editing = isinstance(event.decision, ReviewEditRequest)
        await self._close_task_document(restore_focus=not editing)
        if reviewed is not None:
            self._execute_after_review(reviewed, event.decision)

    async def on_task_result_close_requested(self, event: TaskResult.CloseRequested) -> None:
        event.stop()
        if event.result is not self.query_one(TaskCanvas).document:
            return
        await self._close_task_document()
        if event.return_to_form:
            await self._return_to_workflow(event.task, event.issues, event.section)

    async def _close_task_document(self, *, restore_focus: bool = True) -> None:
        canvas = self.query_one(TaskCanvas)
        document = canvas.document
        if document is None or isinstance(document, TaskProgress):
            return
        await canvas.close_document()
        if self._clears_backup_when_closed(document):
            self.action_clear_task()
        self.refresh_task_view()
        if restore_focus:
            self.call_after_refresh(self._focus_active_task, self.active_task)

    def _clears_backup_when_closed(self, document: Widget | None) -> bool:
        return (
            isinstance(document, TaskResult)
            and document.task_key == "backup"
            and self.active_task == "backup"
            and document.result is self._last_execution_result
            and self._last_execution_result is not None
            and self._last_execution_result.status == "succeeded"
        )

    async def action_execute_current(self) -> None:
        await self.action_review()

    async def action_quit(self) -> None:
        """Quit, but ask first when that would discard something the user entered."""
        if self.running_task is None and self._holds_user_input():
            self._close_nav_menu(refresh=False)
            await self.push_screen(
                ConfirmActionScreen(
                    title="Quit Ethernity?",
                    message="The files and choices you have entered will be discarded.",
                    confirm_label="Quit",
                ),
                self._quit_after_confirmation,
            )
            return
        await self.action_quit_now()

    async def _quit_after_confirmation(self, confirmed: bool | None) -> None:
        if confirmed is True:
            await self.action_quit_now()

    def _holds_user_input(self) -> bool:
        workspace = self.screen_stack[0]
        if self.screen is workspace:
            self._commit_form_inputs()
        states = self._navigation_task_states()
        if self._clears_backup_when_closed(workspace.query_one(TaskCanvas).document):
            states["backup"] = ""
        return (
            any(states.values())
            or any(ui_state.has_invalid_draft() for ui_state in self.workflow_ui_states.values())
            or self.settings_state.save_pending
        )

    def action_help_quit(self) -> None:
        """Name the key that always quits. Textual would name q, which may ask."""
        self.notify("Press [b]ctrl+q[/b] to quit the app", title="Do you want to quit?")

    async def action_quit_now(self) -> None:
        if isinstance(self._driver, DesktopDriver):
            self._driver.request_quit()
            return
        if self.running_task is not None:
            task_label = _TASK_ACTIVITY_LABELS[self.running_task]
            self.notify(
                f"The {task_label} task is writing files. Quit stays disabled until it finishes.",
                title="Write in progress",
                severity="warning",
                timeout=6,
            )
            return
        self.exit()

    async def action_diagnostics(self) -> None:
        state = self._current_state()
        if not self._diagnostics_available(state):
            if self.active_task == "backup":
                self.notify("Choose backup files first.", severity="warning")
            else:
                self.notify(
                    "Diagnostics are available while creating a backup.",
                    severity="warning",
                )
            return
        if self._building_diagnostics:
            self.notify("Ethernity is preparing diagnostics.")
            return
        self._building_diagnostics = True
        self.run_worker(
            self._open_diagnostics(
                self.active_task,
                state.model_copy(deep=True),
                self.screen_stack[0].query_one(TaskCanvas).document,
            ),
            group="diagnostics",
            description="Build backup diagnostics",
        )

    async def _open_diagnostics(
        self, task: TaskKey, snapshot: TaskState, requested_from: Widget | None
    ) -> None:
        """Read the selected files in a thread, then show what they produced."""
        try:
            diagnostics = await ExecutionControl().run_in_thread(
                partial(self._build_diagnostics, snapshot)
            )
        finally:
            self._building_diagnostics = False
        if (
            self._desktop_shutdown_requested
            or self.running_task is not None
            or self._review_pending()
            or self.active_task != task
            or self.screen is not self.screen_stack[0]
        ):
            # Do not cover whatever was opened while the files were being read.
            return
        document = self.query_one(TaskCanvas).document
        if document is not None and document is not requested_from:
            return
        await self.push_screen(DiagnosticsScreen(diagnostics))

    async def action_show_task(self, task: TaskKey) -> None:
        await self._show_task(task)

    async def action_move_down(self) -> None:
        if await self._run_focused_key_binding("down"):
            return
        self._move_focused_selection(1)

    async def action_move_up(self) -> None:
        if await self._run_focused_key_binding("up"):
            return
        self._move_focused_selection(-1)

    async def action_move_left(self) -> None:
        if await self._run_focused_key_binding("left"):
            return
        if self.screen is not self.screen_stack[0]:
            self.screen.focus_previous()
            return
        if not self._move_top_navigation(-1):
            self.action_open_navigation()

    async def action_move_right(self) -> None:
        if await self._run_focused_key_binding("right"):
            return
        if self.screen is not self.screen_stack[0]:
            self.screen.focus_next()
            return
        if self._move_top_navigation(1):
            return
        self._close_nav_menu(restore_focus=False)
        if self.active_task != "settings":
            self.query_one(TaskCanvas).return_to_editor()
        else:
            self._focus_active_task(self.active_task)

    def _move_top_navigation(self, direction: int) -> bool:
        if self.query_one("#task-sidebar").display:
            return False
        buttons = list(self.query("#workbench-navigation Button"))
        focused = self.screen.focused
        if focused not in buttons and not self._nav_menu_open:
            return False
        current = self.query_one("#nav-manage", Button) if self._nav_menu_open else focused
        self._close_nav_menu(restore_focus=False)
        assert current is not None
        self.screen.set_focus(buttons[(buttons.index(current) + direction) % len(buttons)])
        return True

    def _focus_issue(self, issue: TaskIssue | None) -> None:
        selector = issue_focus_selector(self.active_task, issue)
        self._reveal_focus_target(selector)
        try:
            self.query_one(selector).focus()
        except Exception:
            self.query_one(workspace_focus_selector(self.active_task)).focus()

    def _reveal_focus_target(self, selector: str) -> None:
        workspace_id = workflow_definition(self.active_task).workspace_id
        if workspace_id is None:
            return
        try:
            workspace = self.query_one(f"#{workspace_id}", BaseWorkspace)
        except Exception:
            return
        try:
            step = workspace.step_for_target(selector)
        except NoMatches:
            # The caller focuses the task's default control instead.
            return
        if step is not None and step != self.query_one(TaskCanvas).active_step:
            ui_state = self.workflow_ui_states.get(self.active_task)
            if ui_state is not None:
                ui_state.activate(step)
            self.query_one(TaskCanvas).select_step(step)
        target = workspace.query_one(selector)
        for parent in target.ancestors:
            if isinstance(parent, Collapsible):
                parent.collapsed = False
        self.call_after_refresh(target.scroll_visible, animate=False)

    def _move_focused_selection(self, direction: int) -> None:
        focused = self.screen.focused
        if focused is not None and focused.parent == self.query_one("#sidebar-items"):
            buttons = list(self.query("#sidebar-items Button"))
            buttons[(buttons.index(focused) + direction) % len(buttons)].focus()
            return
        if (
            self.screen is self.screen_stack[0]
            and focused is not None
            and focused.parent == self.query_one("#workbench-navigation")
        ):
            if focused.id == "nav-manage":
                self._open_nav_menu()
            else:
                self._focus_active_task(self.active_task)
            return
        if direction > 0:
            self.screen.focus_next()
        else:
            self.screen.focus_previous()

    async def _run_focused_key_binding(self, key: str) -> bool:
        return await run_directional_widget_binding(self.screen.focused, key)

    def _set_workspace_lock(self, locked: bool) -> None:
        for selector in (
            "#task-workspaces",
            "#workbench-steps",
            "#workbench-navigation",
            "#task-sidebar",
            "#task-action-bar",
        ):
            self.query_one(selector).disabled = locked

    def refresh_task_view(self) -> None:
        if not self.is_running:
            return
        task = self.active_task
        state = self._state_for_task(task)
        if isinstance(state, RestoreTaskState):
            self.query_one(WorkspacePreview).invalidate_changed_inputs(state)
        if isinstance(state, SourceAssessableTaskState) and (
            state.source_selection() is not None
            or isinstance(state, RestoreTaskState)
            and (state.recovery_documents or state.recovery_payload_files)
        ):
            # Input must lock immediately, even when a file revision is slow to read.
            self._set_workspace_lock(
                self._preparing_review_task is not None or self.running_task is not None
            )
            self.run_worker(
                partial(self._refresh_view, task, state),
                group="source-view",
                # Textual logs the description, and its default is the text of the task state,
                # including its passphrase.
                description=f"Refresh the {task} view",
                exclusive=True,
            )
            return
        self._apply_task_view(self._present_task(task))

    async def _refresh_view(self, task: TaskKey, state: TaskState) -> None:
        request, sheets = await self._read_revisions(state)
        if self.is_running and self.active_task == task and self._state_for_task(task) is state:
            self._apply_task_view(self._present_task(task, request, sheets))

    @staticmethod
    async def _read_revisions(
        state: TaskState,
    ) -> tuple[SourceAssessmentRequest | None, str | None]:
        if not isinstance(state, SourceAssessableTaskState):
            return None, None
        if not isinstance(state, RestoreTaskState):
            return await state.read_source_request(), None
        while True:
            inputs = state.inspection_inputs()
            sheets = await state.read_sheet_version()
            request = await state.read_source_request()
            if state.inspection_inputs() == inputs:
                return request, sheets

    def _present_task(
        self,
        task: TaskKey,
        request: SourceAssessmentRequest | None = None,
        sheets: str | None = None,
    ) -> _TaskView:
        state = self._state_for_task(task)
        if task == "backup" and self.running_task is None:
            self.backup_estimate_controller.refresh()
        # One source snapshot covers validation, summary and all section editors.
        snapshot = (
            state.presentation_snapshot(request)
            if isinstance(state, SourceAssessableTaskState)
            else nullcontext()
        )
        with snapshot:
            validation, presentation = self._build_task_view(task, state)
            return _TaskView(
                validation,
                presentation,
                LoadedBackupContext.from_state(task, cast(UnlockTaskState, state))
                if task in BACKUP_TASKS
                else None,
                state.inspection_key(sheet_version=sheets)
                if isinstance(state, RestoreTaskState)
                else None,
            )

    def _build_task_view(
        self, task: TaskKey, state: TaskState
    ) -> tuple[TaskValidation, TaskPresentation]:
        validation = state.validate_task()
        preview = state.preview()
        diagnostics_available = self._diagnostics_available(state)
        presentation = build_task_presentation(
            task_key=task,
            title=TASK_TITLES[task],
            state=state,
            validation=validation,
            preview=preview,
            primary_label=review_label(task),
            diagnostics_available=diagnostics_available,
        )
        if is_document_task(task):
            workflow = build_document_workflow(
                task=task,
                state=state,
                validation=validation,
                ui_state=self.workflow_ui_states[task],
                review_summary=presentation.summary,
                review_label=review_label(task),
            )
            if workflow is not None:
                presentation = replace(
                    presentation,
                    workflow=workflow,
                    primary_action=workflow.primary_action,
                )
        return validation, presentation

    def _apply_task_view(self, view: _TaskView) -> None:
        validation, presentation = view.validation, view.presentation
        self._last_validation[self.active_task] = validation
        if view.backup_context is not None:
            self._loaded_backup_context = view.backup_context
        elif (
            self._loaded_backup_context
            and self._loaded_backup_context.source_task == self.active_task
        ):
            self._loaded_backup_context = None
        preparing_task = self._preparing_review_task
        if preparing_task is not None:
            presentation = replace(
                presentation,
                primary_action=replace(
                    presentation.primary_action,
                    label=(
                        "Cancelling review..." if self._cancelling_review else "Preparing review..."
                    ),
                    enabled=False,
                ),
            )
        if self._nav_menu_open:
            self._sync_nav_layout()
        self._refresh_navigation()
        self._refresh_execution_status()
        self.query_one(TaskCanvas).update_task(
            task_key=self.active_task,
            title=TASK_TITLES[self.active_task],
            validation=validation,
            presentation=presentation,
            internals_visible=self._internals_button_enabled(),
            running=self.running_task is not None,
            running_label=(
                _RUNNING_LABELS[self.running_task] if self.running_task is not None else None
            ),
            preparing=preparing_task is not None,
        )
        locked = preparing_task is not None or self.running_task is not None
        self.query_one(WorkspacePreview).sync(
            presentation,
            self.backup_state.facts() if self.active_task == "backup" else None,
            inspection_key=view.inspection_key,
            locked=locked,
        )
        self._set_workspace_lock(locked)
        if self.active_task == "settings":
            self.query_one(TaskCanvas).update_settings_values(self.settings_state)

    def _focus_document_section(self) -> None:
        workspace_id = workflow_definition(self.active_task).workspace_id
        self.query_one(f"#{workspace_id}", DocumentWorkspace).focus_section(
            self.query_one(TaskCanvas).active_step
        )

    def _focus_section_input(self, task: TaskKey, step_key: str) -> None:
        try:
            self.query_one(f"#workflow-{task}-{step_key}-body Input").focus(scroll_visible=True)
        except Exception:
            self._focus_document_section()

    def _refresh_execution_status(self) -> None:
        status = self.query_one("#app-header-status", Label)
        update_static_text(status, app_version_label())
        status.tooltip = None

    def _refresh_navigation(self) -> None:
        if self._nav_menu_open:
            nav = self.query_one("#nav-list", ListView)
            with nav.prevent(ListView.Highlighted):
                sync_nav_active(nav, self.active_task, self._navigation_task_states(MANAGE_TASKS))
        if self._highlighted_task == self.active_task:
            return
        self._highlighted_task = self.active_task
        for key, task in SIDEBAR_TASKS.items():
            button = self.query_one(f"#{key}", Button)
            button.set_class(self.active_task == task, "active-task")
        for button_id, task in DIRECT_NAV_TASKS.items():
            self.query_one(f"#{button_id}", Button).set_class(
                self.active_task == task, "active-task"
            )
        self.query_one("#nav-manage", Button).set_class(
            self.active_task in MANAGE_TASKS, "active-task"
        )

    def _navigation_task_states(
        self, tasks: tuple[TaskKey, ...] = TASK_ORDER
    ) -> dict[TaskKey, NavTaskState]:
        states: dict[TaskKey, NavTaskState] = {}
        for task in tasks:
            if task == "settings":
                states[task] = ""
                continue
            state = cast(TaskState, getattr(self, f"{task}_state"))
            if state.model_dump_json() == self._initial_task_payloads[task]:
                states[task] = ""
                continue
            # An inactive workspace must not inspect its files when the menu opens.
            validation = self._last_validation.get(task)
            if validation is None:
                states[task] = "in-progress"
                continue
            if validation.ready:
                states[task] = "ready"
                continue
            ui_state = self.workflow_ui_states.get(task)
            needs_attention = ui_state is not None and (
                ui_state.attempted_review
                or any(
                    (step_key := step_for_section(task, issue.section)) is not None
                    and ui_state.is_touched(step_key)
                    for issue in validation.issues
                    if issue.severity == "error"
                )
            )
            states[task] = "attention" if needs_attention else "in-progress"
        return states

    async def _show_task(self, task: TaskKey) -> None:
        if not self.is_running or task not in TASK_ORDER:
            return
        if self.screen is not self.screen_stack[0]:
            return
        if self.running_task is not None:
            return
        preparing_task = self._preparing_review_task
        if preparing_task is not None and task != self.active_task:
            task_label = _TASK_ACTIVITY_LABELS[preparing_task]
            self.notify(f"Ethernity is preparing the {task_label} review.")
            return
        await self._close_task_document()
        if task == self.active_task:
            self._close_nav_menu()
            self._refresh_navigation()
            return
        menu_was_open = self._nav_menu_open
        move_workspace_focus = (
            self.query_one("#canvas-task-workspaces").has_focus_within
            or self.query_one("#canvas-settings-workspace").has_focus_within
            or self.query_one(WorkspacePreview).has_focus_within
        )
        await self._reuse_loaded_backup(task)
        ui_state = self.workflow_ui_states.get(task)
        loading = ui_state is not None and ui_state.source_assessment_loading
        state = self._state_for_task(task)
        request, sheets = await self._read_revisions(state)
        view = self._present_task(task, request, sheets)
        # Mount and reveal together so the previous form never paints with a new title.
        with self.batch_update():
            await self.query_one(TaskCanvas).prepare_task(view.presentation)
            self.active_task = task
            self._last_execution_result = None
            self._close_nav_menu(refresh=False, restore_focus=False)
            # The new form must own the active step before anything can take focus.
            self._apply_task_view(view)
            if loading and ui_state is not None and not ui_state.source_assessment_loading:
                # Inspection finished while Textual mounted the new editors. Finish the new
                # view here, so focus does not look for controls that are still loading.
                await self._refresh_view(task, state)
        if menu_was_open or move_workspace_focus:
            self.call_after_refresh(self._focus_active_task, task)

    async def _reuse_loaded_backup(self, task: TaskKey) -> None:
        if task in BACKUP_TASKS and self._loaded_backup_context is not None:
            state = cast(UnlockTaskState, self._state_for_task(task))
            ui_state = self.workflow_ui_states.get(task)
            pristine = (
                not state.model_fields_set
                and state.model_dump_json() == self._initial_task_payloads[task]
                and (ui_state is None or not ui_state.has_invalid_draft())
            )
            context = self._loaded_backup_context
            if pristine and context.apply_to(state):
                if not await state.store_current_assessment(context.request, context.assessment):
                    self.source_assessment_controller.request(task)

    def _focus_active_task(self, task: TaskKey) -> None:
        if not self.is_running or self._nav_menu_open or self.screen is not self.screen_stack[0]:
            return
        canvas = self.query_one(TaskCanvas)
        document = canvas.document
        if document is not None:
            if document.is_mounted:
                document.focus_default()
            return
        if task == self.active_task:
            if canvas.preview_open:
                canvas.toggle_preview()
                return
            if is_document_task(task):
                self._focus_document_section()
            elif task == "settings":
                self.query_one(SettingsForm).focus_active()
            else:
                step = canvas.active_step
                selector = {
                    "files": "#workspace-backup-files",
                    "recovery": "#workspace-backup-recovery-method",
                    "print": "#backup-destination-value",
                    "kit": "#workspace-kit-output",
                    "layout": "#workspace-kit-variant-select",
                    "qr": "#workspace-kit-chunk-size",
                }[step]
                control = self.query_one(selector)
                control.focus(scroll_visible=True)
                control.scroll_visible(animate=False, immediate=True)

    def _open_nav_menu(self) -> None:
        if self.screen is not self.screen_stack[0]:
            return
        self._nav_menu_open = True
        self._refresh_navigation()
        self._sync_nav_layout()
        self._focus_nav_menu()

    def _focus_nav_menu(self) -> None:
        if self._nav_menu_open and self.screen is self.screen_stack[0]:
            self.screen.set_focus(self.query_one("#nav-list", ListView))

    def _close_nav_menu(
        self,
        *,
        refresh: bool = True,
        restore_focus: bool = True,
    ) -> None:
        was_open = self._nav_menu_open
        self._nav_menu_open = False
        if was_open or refresh:
            self._sync_nav_layout()
        if was_open and restore_focus:
            screen = self.screen_stack[0]
            screen.set_focus(screen.query_one("#nav-manage", Button))

    def _sync_nav_layout(self) -> None:
        menu = self.query_one("#nav-menu")
        menu.display = self._nav_menu_open
        if self._nav_menu_open:
            owner = self.query_one("#nav-manage")
            anchor = self.query_one("#nav-menu-anchor")
            assert menu.styles.width is not None
            menu_width = int(menu.styles.width.resolve(self.size, self.size))
            x = max(0, min(owner.region.x, self.size.width - menu_width))
            y = self.query_one("#workbench-navigation").content_region.bottom
            menu.styles.offset = (x - anchor.region.x, y - anchor.region.y)
        self.refresh_bindings()

    def _current_state(self) -> TaskState:
        return self._state_for_task(self.active_task)

    def _state_for_task(self, task: TaskKey) -> TaskState:
        return cast(TaskState, getattr(self, workflow_definition(task).state_attribute))

    @staticmethod
    def _build_diagnostics(state: TaskState) -> TaskDiagnostics:
        diagnostics = getattr(state, "diagnostics", None)
        if callable(diagnostics):
            return cast(TaskDiagnostics, diagnostics())
        return TaskDiagnostics()

    @staticmethod
    def _diagnostics_available(state: TaskState) -> bool:
        available = getattr(state, "diagnostics_available", None)
        if callable(available):
            return bool(available())
        return False

    def _internals_button_enabled(self) -> bool:
        return bool(self.settings_state.setting_value("ui_show_internals"))

    def _execute_after_review(
        self,
        reviewed_task: ReviewedTask,
        confirmed: bool | ReviewEditRequest | None,
    ) -> None:
        if self._desktop_shutdown_requested:
            return
        if isinstance(confirmed, ReviewEditRequest):
            self.call_later(self._edit_review_field, reviewed_task.task, confirmed.section)
            return
        if confirmed is not True:
            return
        self.execution_controller.start(reviewed_task)

    async def _edit_review_field(self, task: TaskKey, section: str) -> None:
        await self._show_task(task)
        step = step_for_section(task, section)
        if step is not None:
            self.workflow_ui_states[task].activate(step)
        await self._refresh_view(task, self._current_state())
        if section in {"signature", "authentication", "variant"}:
            self._focus_section(task, section)
            return
        # Not every section has an editor. Start on the form, so focus is never lost.
        self._focus_active_task(task)
        self._review_edit_task = task
        if section == "qr":
            await self._edit_qr_chunk_size()
        elif section == "freshness":
            await self._edit_expected_head_fingerprint()
        elif section == "unlock":
            await self._edit_current_unlock()
        else:
            await self._edit_section(section)
        # Inline controls return to the task form; modal editors prepare a new review.
        self._review_edit_task = None

    def _present_execution_start(self, reviewed_task: ReviewedTask) -> None:
        self._close_nav_menu(restore_focus=False)
        self._publish_desktop_status(_RUNNING_LABELS[reviewed_task.task], busy=True)
        self._last_execution_result = None
        self.refresh_task_view()
        self.query_one(TaskCanvas).present_document(
            TaskProgress(
                title=_RUNNING_LABELS[reviewed_task.task],
                task=reviewed_task.task,
                destination="\n".join(str(path) for path in reviewed_task.plan.output_paths),
                cancel=self.execution_controller.request_cancel,
            )
        )

    def _present_execution_progress(self, progress: OperationProgress) -> None:
        text = " - ".join(part for part in (progress.stage, progress.count_text) if part)
        self._publish_desktop_status(text, busy=True)
        document = self.query_one(TaskCanvas).document
        if isinstance(document, TaskProgress):
            document.update_progress(progress)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        self.execution_controller.handle_worker_state_changed(event)

    def _present_execution_outcome(
        self,
        reviewed_task: ReviewedTask,
        outcome: ExecutionOutcome,
    ) -> None:
        result = outcome.result
        title = _TASK_ACTIVITY_LABELS[reviewed_task.task].capitalize()
        state = (
            "complete" if result.ok else "cancelled" if result.status == "cancelled" else "failed"
        )
        self._publish_desktop_status(f"{title} {state}", busy=False)
        self._last_execution_result = result
        self._last_reviewed_task = reviewed_task
        if self._desktop_shutdown_requested:
            self._finish_desktop_shutdown()
            return
        self.refresh_task_view()
        recoverable_errors = () if result.ok else reviewed_task.state_snapshot.recoverable_errors()
        return_section = (
            None if result.ok else execution_failure_section(reviewed_task.task, outcome)
        )
        screen = TaskResult(
            task=reviewed_task.task,
            title=TASK_TITLES[reviewed_task.task],
            result=result,
            error=outcome.error_message,
            error_detail=outcome.error_detail,
            failed_stage=outcome.failed_stage,
            output_note=outcome.output_note,
            recoverable_errors=recoverable_errors,
            reviewed_plan=reviewed_task.plan,
            return_section=return_section,
            allow_return=outcome.allow_retry,
            context_actions_enabled=(
                result.ok and reviewed_task.task in {"backup", "add_files", "rebuild"}
            ),
        )
        self.query_one(TaskCanvas).present_document(screen)

    async def _return_to_workflow(
        self,
        task: TaskKey,
        recoverable_errors: tuple[TaskIssue, ...],
        return_section: str | None,
    ) -> None:
        await self._show_task(task)
        first_issue = next(
            (issue for issue in recoverable_errors if issue.severity == "error"),
            recoverable_errors[0] if recoverable_errors else None,
        )
        focus_section = first_issue.section if first_issue is not None else return_section
        if is_document_task(task) and focus_section is not None:
            step_key = _return_step_for_section(task, focus_section)
            if step_key is not None:
                self.workflow_ui_states[task].activate(step_key)
        await self._refresh_view(task, self._current_state())
        if first_issue is not None:
            self.call_after_refresh(self._focus_issue, first_issue)
        elif return_section is not None:
            self.call_after_refresh(self._focus_section, task, return_section)
        else:
            self.call_after_refresh(self._focus_active_task, task)

    def _focus_section(self, task: TaskKey, section: str) -> None:
        selector = blocker_focus_selector(task, section)
        self._reveal_focus_target(selector)
        try:
            self.query_one(selector).focus(scroll_visible=True)
        except Exception:
            self._focus_active_task(task)
