from __future__ import annotations

import multiprocessing
import os
import pickle
import sys
import threading
import time

import psutil
import pytest

from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.security import resource_worker
from ethernity.security.resource_worker import (
    DisposableWorkerError,
    WorkerLimits,
    report_step,
    run_disposable_worker,
)

pytestmark = pytest.mark.portability


def _return_bytes(size: int) -> bytes:
    return b"x" * size


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _count_to(steps: int) -> str:
    for number in range(1, steps + 1):
        report_step(number)
    return "result"


def _count_and_fail(steps: int) -> None:
    _count_to(steps)
    raise ValueError("no such page")


def _count_and_die(steps: int) -> None:
    _count_to(steps)
    os._exit(3)


def _count_without_end() -> None:
    while True:
        report_step(1)


def _tell_process_and_block() -> None:
    report_step(os.getpid())
    # Longer than any limit in here, so only an end from outside is an end.
    time.sleep(120)


def _send_and_return(messages: tuple[bytes, ...]) -> str:
    connection = resource_worker._steps_connection
    assert connection is not None
    for message in messages:
        connection.send_bytes(message)
    return "result"


def _limits(*, wall_seconds: float = 5, output_bytes: int = 1024) -> WorkerLimits:
    return WorkerLimits(
        memory_bytes=256 * 1024 * 1024,
        cpu_seconds=5,
        wall_seconds=wall_seconds,
        output_bytes=output_bytes,
    )


def test_disposable_worker_returns_bounded_output() -> None:
    assert (
        run_disposable_worker(
            "test",
            _return_bytes,
            (8,),
            limits=_limits(),
        )
        == b"x" * 8
    )


@pytest.fixture
def look_only_after_the_end(monkeypatch) -> list[int]:
    """The worker ends between the first look for a message and the look at its process."""

    poll = resource_worker.Connection.poll
    ended: list[int] = []

    def miss_first_poll(connection, timeout=0):
        return poll(connection, timeout) if ended else False

    def finish_before_liveness_check(_operation, process, _monitored, _limits):
        process.join(timeout=5)
        ended.append(process.exitcode)

    monkeypatch.setattr(resource_worker.Connection, "poll", miss_first_poll)
    monkeypatch.setattr(
        resource_worker, "_enforce_parent_observed_limits", finish_before_liveness_check
    )
    return ended


def test_completed_worker_result_is_read_after_timed_poll_misses_it(
    look_only_after_the_end: list[int],
) -> None:
    assert run_disposable_worker("test", _return_bytes, (8,), limits=_limits()) == b"x" * 8
    assert look_only_after_the_end == [0]


def test_disposable_worker_rejects_excessive_output() -> None:
    with pytest.raises(DisposableWorkerError, match="output limit exceeded"):
        run_disposable_worker(
            "test",
            _return_bytes,
            (4096,),
            limits=_limits(output_bytes=128),
        )


def test_disposable_worker_enforces_wall_time() -> None:
    with pytest.raises(DisposableWorkerError, match="wall-time limit"):
        run_disposable_worker(
            "test",
            _sleep,
            (5.0,),
            limits=_limits(wall_seconds=0.2),
        )


def test_cancellation_only_stops_its_own_worker(monkeypatch) -> None:
    outcomes: dict[str, object] = {}
    started = {name: threading.Event() for name in ("cancelled", "independent")}
    control = ExecutionControl()
    enforce_limits = resource_worker._enforce_parent_observed_limits

    def observe_start(operation, process, monitored, limits):
        started[operation].set()
        enforce_limits(operation, process, monitored, limits)

    monkeypatch.setattr(resource_worker, "_enforce_parent_observed_limits", observe_start)

    def run_worker(name: str, operation_control: ExecutionControl, seconds: float) -> None:
        try:
            with execution_session(operation_control):
                run_disposable_worker(name, _sleep, (seconds,), limits=_limits(wall_seconds=10))
            outcomes[name] = "completed"
        except BaseException as exc:
            outcomes[name] = exc

    cancelled = threading.Thread(target=run_worker, args=("cancelled", control, 5.0))
    independent = threading.Thread(target=run_worker, args=("independent", ExecutionControl(), 0.5))
    cancelled.start()
    independent.start()
    try:
        assert all(event.wait(timeout=5) for event in started.values())
        control.request_cancel()
    finally:
        cancelled.join(timeout=7)
        independent.join(timeout=7)
    assert not cancelled.is_alive() and not independent.is_alive()
    assert isinstance(outcomes["cancelled"], OperationCancelled)
    assert outcomes["independent"] == "completed"


def test_cancelled_operation_does_not_start_another_worker(monkeypatch) -> None:
    control = ExecutionControl()
    control.request_cancel()

    def unexpected_start(*_args):
        pytest.fail("cancelled operation started a new subprocess")

    monkeypatch.setattr(resource_worker.multiprocessing, "get_context", unexpected_start)
    with execution_session(control), pytest.raises(OperationCancelled):
        run_disposable_worker("test", _return_bytes, (8,), limits=_limits())


def test_parent_monitor_hard_stops_worker_over_memory_limit(monkeypatch) -> None:
    process = object()
    monitored = type(
        "Monitored",
        (),
        {
            "memory_info": lambda self: type("Memory", (), {"rss": 300 * 1024 * 1024})(),
            "cpu_times": lambda self: type("Cpu", (), {"user": 0.0, "system": 0.0})(),
        },
    )()
    terminated: list[object] = []
    monkeypatch.setattr(resource_worker, "_terminate_process", terminated.append)

    with pytest.raises(DisposableWorkerError, match="memory limit"):
        resource_worker._enforce_parent_observed_limits(
            "test",
            process,
            monitored,
            _limits(),
        )

    assert terminated == [process]


def test_parent_monitor_hard_stops_worker_over_cpu_limit(monkeypatch) -> None:
    process = object()
    monitored = type(
        "Monitored",
        (),
        {
            "memory_info": lambda self: type("Memory", (), {"rss": 1})(),
            "cpu_times": lambda self: type("Cpu", (), {"user": 5.1, "system": 0.0})(),
        },
    )()
    terminated: list[object] = []
    monkeypatch.setattr(resource_worker, "_terminate_process", terminated.append)

    with pytest.raises(DisposableWorkerError, match="CPU limit"):
        resource_worker._enforce_parent_observed_limits(
            "test",
            process,
            monitored,
            _limits(),
        )

    assert terminated == [process]


def test_steps_are_told_in_order_and_before_the_result() -> None:
    told: list[object] = []

    result = run_disposable_worker("test", _count_to, (4,), limits=_limits(), on_step=told.append)
    told.append(result)

    assert told == [1, 2, 3, 4, "result"]


def test_steps_are_told_in_the_thread_that_waits_for_the_worker() -> None:
    # The run and its stop belong to a thread, so a report from another one would find neither.
    threads: list[int] = []

    run_disposable_worker(
        "test",
        _count_to,
        (2,),
        limits=_limits(),
        on_step=lambda _number: threads.append(threading.get_ident()),
    )

    assert threads == [threading.get_ident()] * 2


def test_a_worker_whose_steps_nobody_hears_still_gives_its_result() -> None:
    assert run_disposable_worker("test", _count_to, (3,), limits=_limits()) == "result"


def test_a_worker_whose_steps_nobody_hears_still_gives_its_error() -> None:
    with pytest.raises(DisposableWorkerError, match="^test worker failed: no such page$"):
        run_disposable_worker("test", _count_and_fail, (3,), limits=_limits())


def test_a_step_outside_a_worker_does_nothing() -> None:
    assert _count_to(3) == "result"


def test_the_error_of_a_worker_still_comes_after_its_steps() -> None:
    told: list[int] = []

    with pytest.raises(DisposableWorkerError, match="^test worker failed: no such page$"):
        run_disposable_worker("test", _count_and_fail, (2,), limits=_limits(), on_step=told.append)

    assert told == [1, 2]


def test_steps_do_not_count_as_output() -> None:
    limits = _limits(output_bytes=128)
    told: list[int] = []

    assert (
        run_disposable_worker("test", _count_to, (200,), limits=limits, on_step=told.append)
        == "result"
    )
    assert told == list(range(1, 201))


def test_steps_of_a_worker_that_ended_before_anyone_looked_are_all_told(
    look_only_after_the_end: list[int],
) -> None:
    told: list[int] = []

    result = run_disposable_worker("test", _count_to, (3,), limits=_limits(), on_step=told.append)

    assert (result, told) == ("result", [1, 2, 3])
    assert set(look_only_after_the_end) == {0}


def _assert_ended(operation: str, worker: psutil.Process) -> None:
    """Assert that the worker was gone when its caller went on."""

    assert f"ethernity-{operation}" not in {
        process.name for process in multiprocessing.active_children()
    }
    if sys.platform == "win32":
        # Windows can list the number of a process for a moment after its end. This waits until
        # it is gone, and raises when the worker lives on.
        worker.wait(timeout=5)
    assert not psutil.pid_exists(worker.pid)


@pytest.mark.parametrize("error", (LookupError("nobody listens"), OperationCancelled()))
def test_an_error_of_the_listener_ends_the_worker_and_reaches_the_caller(
    error: BaseException,
) -> None:
    workers: list[psutil.Process] = []

    def refuse(process: int) -> None:
        workers.append(psutil.Process(process))
        raise error

    with pytest.raises(type(error)) as caught:
        run_disposable_worker(
            "refused", _tell_process_and_block, (), limits=_limits(), on_step=refuse
        )

    assert caught.value is error
    (worker,) = workers
    _assert_ended("refused", worker)


def test_a_stop_after_a_step_ends_the_worker() -> None:
    control = ExecutionControl()
    workers: list[psutil.Process] = []

    def stop(process: int) -> None:
        workers.append(psutil.Process(process))
        control.request_cancel()

    with execution_session(control), pytest.raises(OperationCancelled):
        run_disposable_worker(
            "stopped", _tell_process_and_block, (), limits=_limits(), on_step=stop
        )

    (worker,) = workers
    _assert_ended("stopped", worker)


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(pickle.dumps(("step", "one")), id="a step that is no number"),
        pytest.param(pickle.dumps(("step", True)), id="a step that is only true"),
        pytest.param(pickle.dumps(("step", 1.0)), id="a step that is no whole number"),
        pytest.param(pickle.dumps(("page", 1)), id="a message of another kind"),
        pytest.param(pickle.dumps(["ok"]), id="too short"),
        pytest.param(pickle.dumps(("step", 1, 2)), id="too long"),
        pytest.param(pickle.dumps(7), id="no pair at all"),
        pytest.param(b"not a pickle", id="not a pickle"),
        pytest.param(b"", id="nothing"),
    ],
)
def test_a_worker_that_sends_neither_a_step_nor_a_result_fails(message: bytes) -> None:
    told: list[int] = []
    messages = (pickle.dumps(("step", 1)), message, pickle.dumps(("step", 2)))

    with pytest.raises(DisposableWorkerError, match="^test worker"):
        run_disposable_worker(
            "test", _send_and_return, (messages,), limits=_limits(), on_step=told.append
        )

    # Nothing after the bad message counts, not even a good result.
    assert told == [1]


def test_a_worker_that_dies_after_some_steps_gives_no_result() -> None:
    told: list[int] = []

    # Which of the two is said depends on whether the end of the pipe or of the process is seen.
    with pytest.raises(DisposableWorkerError, match="terminated before returning|invalid output"):
        run_disposable_worker("test", _count_and_die, (2,), limits=_limits(), on_step=told.append)

    assert told == [1, 2]


def test_steps_give_a_worker_no_more_time() -> None:
    with pytest.raises(DisposableWorkerError, match="wall-time limit"):
        run_disposable_worker(
            "test",
            _count_without_end,
            (),
            limits=_limits(wall_seconds=1),
            on_step=lambda _number: None,
        )


def test_a_worker_that_keeps_reporting_is_still_watched(monkeypatch) -> None:
    has_reported = threading.Event()

    def over_the_limit_once_it_reported(operation, _process, _monitored, _limits):
        if has_reported.is_set():
            raise DisposableWorkerError(f"{operation} exceeded its memory limit")

    monkeypatch.setattr(
        resource_worker, "_enforce_parent_observed_limits", over_the_limit_once_it_reported
    )

    with pytest.raises(DisposableWorkerError, match="memory limit"):
        run_disposable_worker(
            "test",
            _count_without_end,
            (),
            limits=_limits(wall_seconds=3),
            on_step=lambda _number: has_reported.set(),
        )
