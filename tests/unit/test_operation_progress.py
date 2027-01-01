from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    cancellation_point,
    execution_session,
)
from ethernity.jobs.shared import events, outputs


def test_cancellation_and_commit_are_mutually_exclusive() -> None:
    for _ in range(20):
        control = ExecutionControl()
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def commit(
            control: ExecutionControl, barrier: threading.Barrier, outcomes: list[str]
        ) -> None:
            barrier.wait()
            try:
                control.begin_commit()
                outcomes.append("committed")
            except OperationCancelled:
                outcomes.append("cancelled")

        worker = threading.Thread(target=commit, args=(control, barrier, outcomes))
        worker.start()
        barrier.wait()
        accepted = control.request_cancel()
        worker.join(timeout=2)
        assert outcomes == ["cancelled" if accepted else "committed"]
        assert not control.can_cancel


async def test_cancelled_thread_finishes_cleanup_without_reporting_a_background_error() -> None:
    control = ExecutionControl()
    loop = asyncio.get_running_loop()
    errors = []
    loop.set_exception_handler(lambda _loop, context: errors.append(context["message"]))
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def work() -> None:
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(10)
            cancellation_point()
        finally:
            finished.set()

    task = asyncio.create_task(control.run_in_thread(work))
    try:
        await asyncio.wait_for(started.wait(), 10)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert control.cancel_requested
            assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert finished.is_set()
    assert errors == []


def test_cancelled_restore_removes_staging_and_preserves_destination(tmp_path: Path) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    control = ExecutionControl()

    def cancel_after_first_file(event: events.Event) -> None:
        if event == events.FilesWritten(1, 2):
            control.request_cancel()

    with execution_session(control), events.event_session(cancel_after_first_file):
        with pytest.raises(OperationCancelled):
            outputs.write_recovered_outputs(
                str(destination),
                [
                    (SimpleNamespace(path="first.txt"), b"first"),
                    (SimpleNamespace(path="second.txt"), b"second"),
                ],
            )
    assert destination.is_dir()
    assert list(destination.iterdir()) == []
    assert list(tmp_path.iterdir()) == [destination]


def test_last_checkpoint_prevents_publication_and_commit_rejects_cancellation(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "payload").write_bytes(b"data")
    final = tmp_path / "final"
    control = ExecutionControl()
    control.request_cancel()
    with execution_session(control), pytest.raises(OperationCancelled):
        outputs.commit_prepared_output_dir(staging, final)
    assert not final.exists()
    assert staging.exists()  # The owning workflow performs cleanup when this unwinds.

    control = ExecutionControl()
    with execution_session(control):
        outputs.commit_prepared_output_dir(staging, final)
        assert not control.request_cancel()
        cancellation_point()
    assert (final / "payload").read_bytes() == b"data"


@pytest.mark.parametrize(
    ("doc_type", "kind"),
    (
        ("main", "backup"),
        ("recovery", "guide"),
        ("kit_index", "inventory"),
        ("shard", "sheet"),
        ("signing_key_shard", "signing_sheet"),
        ("kit", "kit"),
    ),
)
def test_a_checked_page_is_told_apart_from_a_drawn_one(doc_type, kind) -> None:
    heard: list[events.Event] = []
    with events.event_session(heard.append):
        events.report_render_page(doc_type, 2, 5)
        events.report_checked_page(doc_type, 2, 5)

    assert heard == [events.PageDrawn(kind, 2, 5), events.PageChecked(kind, 2, 5)]


def test_a_checked_page_needs_nobody_to_hear_of_it() -> None:
    heard: list[events.Event] = []
    with events.event_session(heard.append):
        events.report_render_page("main", 1, 1)
    events.report_checked_page("main", 1, 1)
    assert heard == [events.PageDrawn("backup", 1, 1)]


def test_cancellation_still_applies_without_a_listener() -> None:
    control = ExecutionControl()
    assert control.request_cancel()
    with execution_session(control), pytest.raises(OperationCancelled):
        events.report_checked_page("main", 1, 1)


@pytest.mark.parametrize("report", (events.report_render_page, events.report_checked_page))
def test_a_stop_that_was_asked_for_ends_the_run_before_a_page_is_told(report) -> None:
    heard: list[events.Event] = []
    control = ExecutionControl()
    assert control.request_cancel()

    with execution_session(control), events.event_session(heard.append):
        with pytest.raises(OperationCancelled):
            report("main", 1, 1)

    assert heard == []
