"""The run: what it shows and when, and how it is stopped."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.containers import VerticalScroll
from textual.worker import WorkerFailed

from ethernity.app.desk.backup_edits import BackupEdits
from ethernity.app.desk.execution.job import run_to_ending
from ethernity.app.desk.execution.progress import RunProgress
from ethernity.app.desk.execution.review import ReviewedTask
from ethernity.app.desk.widgets.dialogs import Confirm
from ethernity.app.desktop_session import DesktopShutdownRequested
from ethernity.core.execution_control import ExecutionControl
from tests.support.desk import some_records
from tests.support.runs import PASSPHRASE, OpenRun, backup_job, held_backup, open_run


def saved(tmp_path: Path) -> list[str]:
    """What is in the folder that the backup saves in, hidden files too."""
    return [path.name for path in (tmp_path / "paper").iterdir()]


async def test_the_count_and_ticks_advance_only_after_each_pdf_is_checked(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.wait_to_see("Making your backup", "Read files")
        assert run.number == []

        await run.desk.until(lambda: run.papers == ["empty"] * 6, "the empty papers")
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        assert run.papers == ["preparing", *["empty"] * 5]
        await run.go_on_to("drawn 1", "Backup PDF, checking 14 pages")
        assert run.papers == ["checking", *["empty"] * 5]
        await run.go_on_to("checked 1", "Recovery guide, preparing")
        assert run.papers == ["checked", "preparing", *["empty"] * 4]

        await run.go_on_to("begin 3", "of 6 PDFs", "Inventory, preparing")
        assert run.number == ["2"]
        progress = run.host.progress
        assert progress is not None
        assert (len(progress.finished), progress.document, progress.pages) == (2, "inventory", 1)

        await run.go_on_to("drawn 5", "Shard 2, checking 1 page")
        assert run.number == ["4"]
        await run.go_on_to("testing", "Do shards 1 and 2 open the backup?")
        assert run.papers == ["checked"] * 6


async def test_keys_help_and_home_do_nothing_during_a_run(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.wait_for_look()
        await run.press("question_mark")
        await run.desk.until(lambda: run.host.asked_for_help == 1, "the help before the run")
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        assert run.footer == ["stop"]
        await run.press("question_mark", "n", "r", "m", "w", "q", "enter", "ctrl+p", "tab", "enter")
        await run.desk.settle()
        assert run.host.asked_for_help == 1
        assert run.sees("Making your backup", "Backup PDF, preparing")
        assert len(run.run.states) == 1
        assert not run.answers


async def test_stopping_before_saving_leaves_no_documents(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("drawn 2", "Recovery guide, checking")
        assert saved(tmp_path) != []
        report = run.host.progress
        assert report is not None
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        assert run.papers == ["given up", *["empty"] * 5]
        assert run.footer == []

        # A late report cannot undo the request to stop.
        run.report_again(report)
        await run.desk.settle()
        assert run.sees("Stopping", "Nothing will be saved.")

        # The screen stays until the thread has cleaned up.
        await run.press("escape")
        await run.desk.settle()
        assert run.host.busy
        assert not run.answers

        await run.go_on_to("checked 2", "Stopped")
        assert saved(tmp_path) == []
        assert not run.host.busy
        await run.press("escape")
        ending, act = await run.answer()
        assert (ending.kind, act) == ("stopped", "go_back")


async def test_the_end_does_not_wait_until_every_report_is_drawn(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        handled = len(run.host.said)
        run.report_many_files(1000)
        await run.go_to_the_end()
        await run.wait_to_see("Your backup is ready")
        assert len(run.host.said) - handled < 100


async def test_escape_does_not_wait_until_every_report_is_drawn(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        handled = len(run.host.said)
        run.report_many_files(1000)
        await run.desk.press_at_once("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        assert run.host.said_when_stopped is not None
        assert run.host.said_when_stopped - handled < 100


@pytest.mark.parametrize("report_was_late", [False, True])
async def test_stop_is_off_while_saving_and_says_so(tmp_path: Path, report_was_late: bool) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        if report_was_late:
            await run.go_on_to(
                "testing", "Do shards 1 and 2 open the backup?", "esc stops and saves nothing"
            )
            (control,) = run.host.controls
            control.begin_commit()
        else:
            await run.go_on_to("saving", "Saving. This can't be stopped now.")
            assert run.footer == []
        await run.press("escape")
        await run.wait_to_see("Making your backup", "Saving. This can't be stopped now.")
        assert (run.host.said_when_stopped is not None) == report_was_late
        await run.go_on_to("end", "Your backup is ready")
        assert saved(tmp_path) == ["backup-0123456789abcdef"]


async def test_an_error_becomes_an_ending_without_the_passphrase(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path), passphrase=PASSPHRASE)
    async with open_run(state) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        run.run.error = LookupError(f"no such word in {PASSPHRASE}")
        await run.go_on_to("end", "Your backup was not made")
        assert not run.host.busy
        assert saved(tmp_path) == []
        await run.press("escape")
        ending, act = await run.answer()
        assert (ending.kind, act) == ("failed_before_saving", "go_back")
        assert PASSPHRASE not in ending.detail
        told = " ".join([*run.host.said, *run.host.descriptions, run.desk.text])
        assert "Make the files of the task" in told
        assert PASSPHRASE not in told


def test_a_fault_of_the_desk_does_not_become_an_ending(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path))
    job = backup_job(state)
    state.run.prepare(job.plan.documents)
    state.run.release()

    def show(progress: RunProgress) -> None:
        if progress.stage is not None:
            raise LookupError("a fault of the desk")

    reviewed = ReviewedTask.capture(job.state)
    with state.run.held_job(), pytest.raises(LookupError, match="a fault of the desk"):
        run_to_ending(job, reviewed, ExecutionControl(), show)
    assert saved(tmp_path) == []


async def _cover_with_a_question(run: OpenRun) -> None:
    question = Confirm("A question?", "It covers the run.", yes="Yes", no="No")
    run.host.call_later(run.host.push_screen, question)
    await run.wait_to_see("A question?")


async def test_a_run_ends_behind_a_question(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await _cover_with_a_question(run)
        run.run.release()
        await run.desk.until(lambda: not run.host.busy, "the end of the run")
        assert run.host.result is not None
        await run.press("escape")
        await run.wait_to_see("Your backup is ready")


@pytest.mark.parametrize("cancel", [False, True])
async def test_closing_the_window_waits_for_the_run(tmp_path: Path, cancel: bool) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("drawn 2", "Recovery guide, checking")
        run.host.post_message(DesktopShutdownRequested(cancel_write=cancel))
        await run.desk.settle()
        assert run.host.busy
        assert not run.desk.closed
        run.run.release()
        await run.desk.until(lambda: run.desk.closed, "the window to close")
        assert not run.host.busy
        assert saved(tmp_path) == ([] if cancel else ["backup-0123456789abcdef"])


async def test_many_papers_can_be_scrolled_during_the_look(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path))
    BackupEdits().set_sheet_count(state, 40)
    async with open_run(state) as run:
        await run.wait_for_look()
        await run.desk.until(lambda: len(run.papers) == 43, "the papers")
        await run.press("tab", "tab", "end")
        await run.wait_to_see("Shard 40")
        assert isinstance(run.host.screen.focused, VerticalScroll)


async def test_a_fault_in_the_run_itself_closes_the_app_with_a_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ended: list[bool] = []

    with pytest.raises(WorkerFailed, match="no_such_part"):
        state = held_backup(some_records(tmp_path), passphrase=PASSPHRASE)
        # Its words for the result can't be made. That is no failure of the backup.
        async with open_run(
            state, job=lambda state: backup_job(state, ends={"no_such_part": ""})
        ) as run:
            await run.start()
            run.run.release()
            await run.desk.until(lambda: run.desk.closed, "the desk to close")
            ended.append(run.ending is None)
    assert ended == [True]
    report = capsys.readouterr().err
    assert "no_such_part" in report
    assert "ending = run_to_ending(" in report
    assert PASSPHRASE not in report
