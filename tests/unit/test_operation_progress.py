from __future__ import annotations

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
from ethernity.workflows.shared import events, outputs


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


def test_cancelled_restore_removes_staging_and_preserves_destination(tmp_path: Path) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    control = ExecutionControl()

    class CancelAfterFirstFile:
        def emit(self, event_type: str, **payload: object) -> None:
            if event_type == "progress" and payload.get("current") == 1:
                control.request_cancel()

    with execution_session(control), events.event_session(CancelAfterFirstFile()):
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


class Heard:
    def __init__(self) -> None:
        self.told: list[tuple[str, dict[str, object]]] = []

    def emit(self, event_type: str, **payload: object) -> None:
        self.told.append((event_type, payload))


def test_a_checked_page_is_told_apart_from_a_drawn_one() -> None:
    heard = Heard()

    with events.event_session(heard):
        events.report_render_page("recovery", 2, 5)
        events.report_checked_page("recovery", 2, 5)

    drawn, checked = (
        (
            "progress",
            {
                "phase": "render",
                "current": 2,
                "total": 5,
                "unit": unit,
                "label": None,
                "details": {"document_type": "recovery"},
            },
        )
        for unit in ("pages", "checked pages")
    )
    assert heard.told == [drawn, checked]


def test_a_checked_page_needs_nobody_to_hear_of_it() -> None:
    assert events.active_event_sink() is None
    events.report_checked_page("main", 1, 1)


@pytest.mark.parametrize("report", (events.report_render_page, events.report_checked_page))
def test_a_stop_that_was_asked_for_ends_the_run_before_a_page_is_told(report) -> None:
    heard = Heard()
    control = ExecutionControl()
    assert control.request_cancel()

    with execution_session(control), events.event_session(heard):
        with pytest.raises(OperationCancelled):
            report("main", 1, 1)

    assert heard.told == []
