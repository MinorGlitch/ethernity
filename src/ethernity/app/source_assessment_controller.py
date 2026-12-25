from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from functools import partial
from typing import Protocol, cast

from textual.app import App

from ethernity.app.workflow_state import WorkflowUiState
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    cancellation_point,
    execution_session,
)
from ethernity.tasks import source_assessment as source_assessment_module
from ethernity.tasks.source_assessment import (
    SourceAssessableTaskState,
    SourceAssessment,
    SourceAssessmentRequest,
    SourceSelection,
)
from ethernity.tasks.task_types import TaskKey


class _SourceAssessmentHost(Protocol):
    active_task: TaskKey
    workflow_ui_states: dict[TaskKey, WorkflowUiState]

    @property
    def is_running(self) -> bool: ...

    def refresh_task_view(self) -> None: ...


@dataclass
class _AssessmentRun:
    selection: SourceSelection
    control: ExecutionControl = field(default_factory=ExecutionControl)
    completion: asyncio.Event = field(default_factory=asyncio.Event)

    def assess(self, request: SourceAssessmentRequest) -> SourceAssessment:
        with execution_session(self.control):
            cancellation_point()
            result = source_assessment_module.assess_source_request(request)
            cancellation_point()
            return result


class SourceAssessmentController:
    """Own the asynchronous lifecycle for read-only source inspection."""

    def __init__(self, app: _SourceAssessmentHost) -> None:
        self._app = app
        self._runs: dict[TaskKey, _AssessmentRun] = {}
        self._closed = False

    def close(self) -> None:
        self._closed = True
        for task in tuple(self._runs):
            self._cancel(task)

    def _cancel(self, task: TaskKey) -> None:
        previous = self._runs.pop(task, None)
        if previous is not None:
            previous.control.request_cancel()
            previous.completion.set()
        self._refresh(task)

    def _refresh(self, task: TaskKey) -> None:
        ui_state = self._app.workflow_ui_states.get(task)
        if ui_state is not None:
            ui_state.source_assessment_loading = task in self._runs
        if self._app.is_running and self._app.active_task == task:
            self._app.refresh_task_view()

    def request(self, task: TaskKey) -> None:
        """Schedule an assessment after a source mutation without blocking the UI."""

        if self._closed:
            return
        state = self._state(task)
        ui_state = self._app.workflow_ui_states.get(task)
        if state is None or ui_state is None:
            self._cancel(task)
            return

        selection = state.source_selection()
        if selection is None:
            self._cancel(task)
            return
        previous = self._runs.get(task)
        if previous is not None:
            previous.control.request_cancel()
            previous.completion.set()
        run = _AssessmentRun(selection)
        self._runs[task] = run
        self._refresh(task)
        app = cast(App[object], self._app)
        app.run_worker(
            partial(self._assess, task, run),
            name=f"assess-{task}-source",
            # Textual otherwise logs the arguments, which include pasted recovery text.
            description=f"Inspect the {task} source",
            group=f"assess-{task}-source",
            exclusive=True,
        )

    async def ensure_current(self, task: TaskKey) -> SourceAssessment | None:
        """Await a missing current assessment before opening final review."""

        while not self._closed:
            state = self._state(task)
            if state is None:
                return None
            run = self._runs.get(task)
            if run is None:
                request = await state.read_source_request()
                if request is None or self._closed:
                    return None
                with state.presentation_snapshot(request):
                    current = state.current_source_assessment()
                if current is not None:
                    return current
                self.request(task)
                run = self._runs.get(task)
                if run is None:
                    return None
            await run.completion.wait()
        return None

    async def _assess(
        self,
        task: TaskKey,
        run: _AssessmentRun,
    ) -> None:
        state = self._state(task)
        if state is None:
            self._finish(task, run)
            return
        try:
            request = await asyncio.to_thread(run.selection.snapshot)
            assessment = await asyncio.to_thread(run.assess, request)
            if self._runs.get(task) is run:
                await state.store_current_assessment(request, assessment)
        except asyncio.CancelledError:
            run.control.request_cancel()
            raise
        except OperationCancelled:
            pass
        finally:
            self._finish(task, run)

    def _finish(self, task: TaskKey, run: _AssessmentRun) -> None:
        run.completion.set()
        if self._runs.get(task) is run:
            del self._runs[task]
            self._refresh(task)

    def _state(self, task: TaskKey) -> SourceAssessableTaskState | None:
        state = getattr(self._app, f"{task}_state", None)
        return state if isinstance(state, SourceAssessableTaskState) else None
