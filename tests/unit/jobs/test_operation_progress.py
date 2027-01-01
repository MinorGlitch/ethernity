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
from ethernity.jobs.shared.notices import WorkflowNotice

pytestmark = pytest.mark.portability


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


@pytest.mark.parametrize("written", [1, 2])
def test_cancelled_restore_removes_staging_and_preserves_destination(
    tmp_path: Path, written: int
) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    control = ExecutionControl()

    def cancel_after_write(event: events.Event) -> None:
        if event == events.FilesWritten(written, 2):
            assert control.request_cancel()

    with execution_session(control), events.event_session(cancel_after_write):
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


@pytest.mark.parametrize("existing", [True, False])
def test_restore_rejects_cancellation_at_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    monkeypatch.setattr(outputs, "_is_posix", lambda: False)
    destination = tmp_path / "restore"
    if existing:
        destination.mkdir()
    control = ExecutionControl()
    accepted = []

    def cancel_at_save(event: events.Event) -> None:
        if event is events.Phase.SAVE:
            assert destination.exists() is existing
            assert not (destination / "note.txt").exists()
            accepted.append(control.request_cancel())

    with execution_session(control), events.event_session(cancel_at_save):
        outputs.write_recovered_outputs(
            str(destination),
            [(SimpleNamespace(path="note.txt"), b"note")],
            single_entry_output_is_directory=True,
        )
    assert accepted == [False]
    assert (destination / "note.txt").read_bytes() == b"note"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("posix", [True, False])
def test_failed_restore_promotion_preserves_the_original_empty_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posix: bool
) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    original = destination.stat()
    monkeypatch.setattr(outputs, "_is_posix", lambda: posix)
    move = Path.replace if posix else Path.rename

    def fail_promotion(path: Path, target: Path) -> Path:
        if target == destination and (path / "note.txt").exists():
            assert (path / "note.txt").read_bytes() == b"note"
            raise OSError("promotion failed")
        return move(path, target)

    monkeypatch.setattr(Path, "replace" if posix else "rename", fail_promotion)
    with pytest.raises(OSError, match="promotion failed"):
        outputs.write_recovered_outputs(
            str(destination), [(SimpleNamespace(path="note.txt"), b"note")]
        )
    assert destination.stat().st_ino == original.st_ino
    assert list(destination.iterdir()) == []
    assert list(tmp_path.iterdir()) == [destination]


def test_restore_preserves_files_created_during_staging(tmp_path: Path) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    note = destination / "note.txt"

    def add_file(event: events.Event) -> None:
        if event == events.FilesWritten(1, 1):
            note.write_bytes(b"keep")

    with events.event_session(add_file), pytest.raises(ValueError, match="is not empty"):
        outputs.write_recovered_outputs(
            str(destination), [(SimpleNamespace(path="note.txt"), b"new")]
        )
    assert note.read_bytes() == b"keep"
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize("when", ["before_move", "after_publication"])
def test_restore_preserves_files_added_to_the_original_during_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    destination = tmp_path / "restore"
    destination.mkdir()
    monkeypatch.setattr(outputs, "_is_posix", lambda: False)
    rename = Path.rename

    original = destination

    def add_file(path: Path, target: Path) -> Path:
        nonlocal original
        if path == destination:
            original = target
            if when == "before_move":
                (path / "note.txt").write_bytes(b"keep")
        moved = rename(path, target)
        if target == destination and when == "after_publication":
            (original / "note.txt").write_bytes(b"keep")
        return moved

    monkeypatch.setattr(Path, "rename", add_file)
    entries = [(SimpleNamespace(path="note.txt"), b"new")]
    if when == "before_move":
        with pytest.raises(ValueError, match="is not empty") as refused:
            outputs.write_recovered_outputs(str(destination), entries)
        assert str(destination) in str(refused.value)
        assert str(original) not in str(refused.value)
        assert (destination / "note.txt").read_bytes() == b"keep"
        assert list(tmp_path.iterdir()) == [destination]
    else:
        heard: list[events.Event] = []
        with events.event_session(heard.append):
            outputs.write_recovered_outputs(str(destination), entries)
        assert (destination / "note.txt").read_bytes() == b"new"
        assert (original / "note.txt").read_bytes() == b"keep"
        assert set(tmp_path.iterdir()) == {destination, original}
        assert isinstance(heard[-1], WorkflowNotice)
        assert str(original) in heard[-1].message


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
