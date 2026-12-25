"""Keys, cancellation and repeated requests while a review is being prepared."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from time import monotonic

import pytest
from textual import events
from textual.containers import VerticalScroll
from textual.dom import DOMNode
from textual.geometry import Offset
from textual.widgets import Button
from textual.worker import Worker

from ethernity.app.application import EthernityApp
from ethernity.app.widgets.review_task import TaskReview
from ethernity.app.widgets.task_canvas import TaskCanvas
from ethernity.core.execution_control import cancellation_point
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.models import TaskExecutionResult
from ethernity.tasks.restore import RestoreTaskState
from ethernity.tasks.settings import SettingsTaskState
from ethernity.tasks.task_types import TaskKey, TaskState
from tests.support.app import run_app_test
from tests.support.pilot import wait_for_review_preparation, wait_for_widget

pytestmark = pytest.mark.usefixtures("isolated_app_settings")

PASSPHRASE = "test-only phrase"


class _HeldPreparation:
    """Keep the preparation thread busy until the test releases or cancels it."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.stops_when_cancelled = True
        self.started = 0
        self.finished = 0
        self.writes = 0

    def prepare(self) -> None:
        self.started += 1
        deadline = monotonic() + 10
        try:
            while not self.release.wait(0.01):
                assert monotonic() < deadline, "The test did not release the preparation."
                if self.stops_when_cancelled:
                    cancellation_point()
        finally:
            self.finished += 1

    def write(self) -> TaskExecutionResult:
        self.writes += 1
        return TaskExecutionResult(status="succeeded", message="Backup complete.")


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[_HeldPreparation]:
    preparation = _HeldPreparation()

    def prepare_review(_state: TaskState, *, force: bool = False) -> None:
        # The snapshot prepares again without force. Only the first pass is held.
        if force:
            preparation.prepare()

    for state in (BackupTaskState, RestoreTaskState):
        monkeypatch.setattr(state, "prepare_review", prepare_review, raising=False)
    monkeypatch.setattr(BackupTaskState, "execute", lambda _state: preparation.write())
    yield preparation
    preparation.release.set()


class _HeldOpening:
    """Keep a drawn review in its short opening delay until the test ends it."""

    def __init__(self) -> None:
        self.timers: list[tuple[float, Callable[[], None]]] = []

    def finish(self) -> None:
        ((delay, finish_opening),) = self.timers
        self.timers.clear()
        # Long enough for the second press of a double Enter or a double click.
        assert delay >= 0.2
        finish_opening()


@pytest.fixture
def opening(monkeypatch: pytest.MonkeyPatch) -> _HeldOpening:
    held_opening = _HeldOpening()
    set_timer = TaskCanvas.set_timer

    def hold_opening_timer(self, delay, callback=None, **kwargs):
        if isinstance(callback, partial) and callback.func == self._finish_opening:
            held_opening.timers.append((delay, callback))
            return None
        return set_timer(self, delay, callback, **kwargs)

    monkeypatch.setattr(TaskCanvas, "set_timer", hold_opening_timer)
    return held_opening


def _app(tmp_path: Path) -> EthernityApp:
    source = tmp_path / "record.txt"
    source.write_text("Family records\n")
    settings = SettingsTaskState.from_current()
    # The Diagnostics button is a second place for focus to land beside Review.
    settings.set_setting_value("ui_show_internals", True)
    return EthernityApp(
        backup_state=BackupTaskState(
            input_paths=[source], passphrase=PASSPHRASE, output_dir=tmp_path / "documents"
        ),
        restore_state=RestoreTaskState(
            source_paths=[tmp_path / "scan.pdf"],
            passphrase=PASSPHRASE,
            output_path=tmp_path / "recovered",
        ),
        settings_state=settings,
    )


async def _until(condition: Callable[[], bool], description: str) -> None:
    """Poll without the pilot, which cannot settle while the app is waiting for a thread."""
    deadline = monotonic() + 5
    while not condition():
        assert monotonic() < deadline, f"Timed out waiting for {description}."
        await asyncio.sleep(0.01)


async def _start(app: EthernityApp, held: _HeldPreparation, selector: str) -> None:
    control = app.query_one(selector)
    control.focus()
    await _until(lambda: app.focused is control, f"{selector} to receive focus")
    app.simulate_key("enter" if selector == "#canvas-primary" else "ctrl+r")
    await _until(lambda: held.started == 1, "the preparation to start")


def _send_mouse(app: EthernityApp, kind: type[events.MouseEvent], offset: Offset) -> None:
    """Send the event through the app, as a terminal does. Pilot.click skips the app."""
    app.post_message(
        kind(
            widget=None,
            x=offset.x,
            y=offset.y,
            delta_x=0,
            delta_y=0,
            button=1,
            shift=False,
            meta=False,
            ctrl=False,
        )
    )


def _click(app: EthernityApp, offset: Offset) -> None:
    _send_mouse(app, events.MouseDown, offset)
    _send_mouse(app, events.MouseUp, offset)


def _shown_review(app: EthernityApp) -> TaskReview | None:
    document = app.query_one(TaskCanvas).document
    return document if isinstance(document, TaskReview) and document.has_focus_within else None


@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
@pytest.mark.parametrize(
    "keys", [("enter",), ("q", "2", "question_mark", "ctrl+p", "f4", "tab", "enter", "space")]
)
def test_keys_typed_during_preparation_are_dropped(
    held: _HeldPreparation, tmp_path: Path, keys: tuple[str, ...], size: tuple[int, int]
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=size) as pilot:
            await _start(app, held, "#canvas-primary")
            for key in keys:
                app.simulate_key(key)
                await asyncio.sleep(0.02)
            focused_while_preparing = app.focused
            held.release.set()
            await _until(lambda: held.writes > 0 or _shown_review(app) is not None, "the review")
            await pilot.pause(0.1)
            assert held.writes == 0
            assert focused_while_preparing is None
            assert app.is_running
            assert app.active_task == "backup"
            assert app.screen is app.screen_stack[0]
            review = _shown_review(app)
            assert review is not None
            assert app.focused is review.query_one("#review-execute", Button)

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
@pytest.mark.parametrize(
    ("task", "selector"),
    [
        ("backup", "#canvas-primary"),
        ("backup", "#workspace-backup-paper-size"),
        ("restore", "#canvas-primary"),
        ("restore", "#workflow-restore-source-body-load"),
    ],
)
def test_escape_cancels_preparation_and_returns_focus(
    held: _HeldPreparation, tmp_path: Path, task: TaskKey, selector: str, size: tuple[int, int]
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=size) as pilot:
            await app._show_task(task)
            await pilot.pause()
            await _start(app, held, selector)
            assert app.query_one("#task-workspaces").disabled
            app.simulate_key("escape")
            await _until(lambda: not app.query_one("#task-workspaces").disabled, "the form")
            assert not held.release.is_set()
            assert held.finished == 1
            await _until(lambda: app.focused is app.query_one(selector), "focus to return")
            await pilot.pause(0.1)
            assert app.query_one(TaskCanvas).document is None
            primary = app.query_one("#canvas-primary", Button)
            assert str(primary.label) == f"Review {task}"
            assert not primary.disabled

            # The next request is a normal one.
            held.release.set()
            app.simulate_key("ctrl+r")
            await _until(lambda: _shown_review(app) is not None, "the next review")
            assert held.started == 2

    asyncio.run(run())


def test_cancelled_preparation_keeps_the_form_locked_until_its_thread_stops(
    held: _HeldPreparation, tmp_path: Path
) -> None:
    held.stops_when_cancelled = False

    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            await _start(app, held, "#canvas-primary")
            app.simulate_key("escape")
            primary = app.query_one("#canvas-primary", Button)
            await _until(lambda: str(primary.label) == "Cancelling review...", "the new label")
            app.simulate_key("escape")
            app.simulate_key("ctrl+r")
            await asyncio.sleep(0.1)
            assert app.query_one("#task-workspaces").disabled
            assert held.started == 1

            held.release.set()
            await _until(lambda: app.focused is primary, "focus to return")
            await pilot.pause(0.1)
            assert app.query_one(TaskCanvas).document is None
            assert not app.query_one("#task-workspaces").disabled
            assert held.started == 1

    asyncio.run(run())


def test_quitting_stops_the_preparation(held: _HeldPreparation, tmp_path: Path) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)):
            await _start(app, held, "#canvas-primary")
            app.simulate_key("ctrl+q")
            await _until(lambda: not app.is_running, "the app to close")
            await _until(lambda: held.finished == 1, "the preparation to stop")
            assert not held.release.is_set()

    asyncio.run(run())


def test_second_request_does_not_start_a_second_preparation(
    held: _HeldPreparation, tmp_path: Path
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36), notifications=True) as pilot:
            await _start(app, held, "#canvas-primary")
            app.simulate_key("ctrl+r")
            await asyncio.sleep(0.1)
            held.release.set()
            await _until(lambda: _shown_review(app) is not None, "the review")
            await pilot.pause(0.1)
            assert held.started == 1
            assert _shown_review(app) is not None
            assert [n.message for n in app._notifications] == [
                "Ethernity is preparing the backup review."
            ]

    asyncio.run(run())


def test_enter_as_the_review_appears_does_not_start_the_backup(
    held: _HeldPreparation, opening: _HeldOpening, tmp_path: Path
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            await _start(app, held, "#canvas-primary")
            held.release.set()
            while _shown_review(app) is None:
                app.simulate_key("enter")
                await asyncio.sleep(0)
            # The second press of a double Enter can come just after the review is drawn.
            app.simulate_key("enter")
            await _until(lambda: bool(opening.timers), "the review to be drawn")
            await pilot.pause()
            assert held.writes == 0
            app.simulate_key("enter")
            await pilot.pause()
            assert held.writes == 0
            opening.finish()
            await wait_for_review_preparation(pilot)
            assert held.writes == 0
            review = _shown_review(app)
            assert review is not None
            assert app.focused is review.query_one("#review-execute", Button)

            app.simulate_key("enter")
            await wait_for_widget(pilot, "#result-close")
            assert held.writes == 1

    asyncio.run(run())


@pytest.mark.parametrize("size", [(80, 24), (100, 30)])
def test_double_click_on_review_does_not_start_the_backup(
    held: _HeldPreparation, opening: _HeldOpening, tmp_path: Path, size: tuple[int, int]
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=size) as pilot:
            position = app.query_one("#canvas-primary").region.center
            pointer = Offset(int(position[0]), int(position[1]))
            _click(app, pointer)
            await _until(lambda: held.started == 1, "the preparation to start")
            held.release.set()
            await _until(lambda: bool(opening.timers), "the review to be drawn")
            await pilot.pause()
            review = _shown_review(app)
            assert review is not None
            # The button that starts the backup is now under the pointer.
            assert app.get_widget_at(*pointer)[0] is review.query_one("#review-execute", Button)

            _click(app, pointer)
            await pilot.pause()
            assert held.writes == 0
            assert _shown_review(app) is review

            opening.finish()
            _click(app, pointer)
            await wait_for_widget(pilot, "#result-close")
            assert held.writes == 1

    asyncio.run(run())


def test_release_of_a_dropped_press_does_not_click(
    held: _HeldPreparation, opening: _HeldOpening, tmp_path: Path
) -> None:
    held.release.set()

    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            manage = app.query_one("#nav-manage", Button).region.offset
            for menu_open in (True, False):
                _click(app, manage)
                await pilot.pause()
                assert app._nav_menu_open is menu_open
            app.simulate_key("ctrl+r")
            await _until(lambda: bool(opening.timers), "the review to be drawn")
            _send_mouse(app, events.MouseDown, manage)
            await pilot.pause()
            opening.finish()
            _send_mouse(app, events.MouseUp, manage)
            await pilot.pause()
            assert not app._nav_menu_open

            _click(app, manage)
            await pilot.pause()
            assert app._nav_menu_open

    asyncio.run(run())


def test_scrolling_and_releasing_the_mouse_work_as_the_review_appears(
    held: _HeldPreparation, opening: _HeldOpening, tmp_path: Path
) -> None:
    held.release.set()

    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(80, 24)) as pilot:
            _send_mouse(app, events.MouseDown, Offset(0, 0))
            await pilot.pause()
            assert app.screen._mouse_down_offset == Offset(0, 0)
            app.simulate_key("ctrl+r")
            await _until(lambda: bool(opening.timers), "the review to be drawn")
            _send_mouse(app, events.MouseUp, Offset(0, 0))
            await pilot.pause()
            assert app.screen._mouse_down_offset is None

            review = _shown_review(app)
            assert review is not None
            body = review.query_one("#review-body", VerticalScroll)
            assert body.max_scroll_y > 0
            pointer = body.region.offset + (2, 2)
            _send_mouse(app, events.MouseMove, pointer)
            _send_mouse(app, events.MouseScrollDown, pointer)
            await pilot.pause()
            assert app.mouse_position == pointer
            assert body.scroll_y > 0
            assert app.query_one(TaskCanvas).review_opening

    asyncio.run(run())


def test_escape_before_the_review_is_drawn_returns_to_the_form(
    held: _HeldPreparation, tmp_path: Path
) -> None:
    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            await _start(app, held, "#canvas-primary")
            held.release.set()
            canvas = app.query_one(TaskCanvas)
            while canvas.document is None:
                await asyncio.sleep(0)
            app.simulate_key("escape")
            await _until(lambda: canvas.document is None, "the review to close")
            await pilot.pause(0.1)
            assert canvas.document is None
            assert not app.query(TaskReview)
            assert app.query_one("#canvas-task-workspaces").has_focus_within

    asyncio.run(run())


def test_every_review_request_prepares_in_the_same_worker(
    held: _HeldPreparation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held.release.set()
    workers: list[Worker[object]] = []
    run_worker = DOMNode.run_worker

    def record_worker(self, *args, **kwargs):
        worker = run_worker(self, *args, **kwargs)
        if worker.group == "review-preparation":
            workers.append(worker)
        return worker

    monkeypatch.setattr(DOMNode, "run_worker", record_worker)

    async def run() -> None:
        app = _app(tmp_path)
        async with run_app_test(app, size=(120, 36)) as pilot:
            seen: list[TaskReview] = []

            async def review_opens(request: str) -> None:
                def opened() -> bool:
                    review = _shown_review(app)
                    return review is not None and all(review is not old for old in seen)

                await _until(opened, f"the review from {request}")
                review = _shown_review(app)
                assert review is not None
                seen.append(review)
                await wait_for_review_preparation(pilot)
                assert len(workers) == len(seen)

            async def close() -> None:
                await pilot.press("escape")
                await _until(lambda: app.query_one(TaskCanvas).document is None, "the form")

            app.query_one("#canvas-primary", Button).press()
            await review_opens("the button")
            await close()

            await pilot.press("ctrl+r")
            await review_opens("the shortcut")
            await close()

            await pilot.press("ctrl+p")
            await pilot.press(*"review")
            await pilot.pause(0.5)
            await pilot.press("enter")
            await review_opens("the command palette")

            next(
                button
                for button in seen[-1].query(Button).results(Button)
                if (button.id or "").startswith("review-edit-output-")
            ).press()
            await _until(lambda: app.screen is not app.screen_stack[0], "the output editor")
            await pilot.press("escape")
            await review_opens("an edit")

            assert len(workers) == 4
            for worker in workers:
                assert worker.description == "Prepare the backup review"
                assert PASSPHRASE not in repr(worker)

    asyncio.run(run())
