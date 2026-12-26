"""The run: what it shows and when, and how it is stopped."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.containers import VerticalScroll
from textual.worker import WorkerFailed

from ethernity.app.desk.dialogs import Confirm
from ethernity.app.desk.run_screen import PacedReports, run_to_ending
from ethernity.app.desktop_session import DesktopShutdownRequested
from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.reviewed import ReviewedTask
from ethernity.tasks.run_progress import RunProgress
from tests.support.desk_backup import on_the_desk
from tests.support.desk_dialogs import some_records
from tests.support.desk_run import (
    PASSPHRASE,
    HeldClock,
    OpenRun,
    backup_job,
    held_backup,
    open_run,
)


def saved(tmp_path: Path) -> list[str]:
    """What is in the folder that the backup saves in, hidden files too."""
    return [path.name for path in (tmp_path / "paper").iterdir()]


@on_the_desk
async def test_no_number_before_the_first_report_and_then_the_last_one(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.wait_to_see("Making your backup", "Read files")
        assert run.number == []

        await run.go_on_to("begin 3", "of 6 PDFs", "Inventory, preparing")
        assert run.number == ["2"]
        progress = run.host.progress
        assert progress is not None
        assert (len(progress.finished), progress.document, progress.pages) == (2, "inventory", 1)

        await run.go_on_to("drawn 5", "Recovery sheet 2, checking 1 page")
        assert run.number == ["4"]


@on_the_desk
async def test_a_paper_gets_its_tick_only_when_it_is_checked(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.desk.until(lambda: run.papers == ["empty"] * 6, "the empty papers")
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        assert run.papers == ["preparing", *["empty"] * 5]
        await run.go_on_to("drawn 1", "Backup PDF, checking 14 pages")
        assert run.papers == ["checking", *["empty"] * 5]
        await run.go_on_to("checked 1", "Recovery guide, preparing")
        assert run.papers == ["checked", "preparing", *["empty"] * 4]
        await run.go_on_to("testing", "Do sheets 1 and 2 open the backup?")
        assert run.papers == ["checked"] * 6


@on_the_desk
async def test_a_run_ends_with_its_files_and_goes_back(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("end", "Your backup is ready")
        assert saved(tmp_path) == ["backup-0123456789abcdef"]
        assert not run.host.busy
        assert run.host.result is not None
        await run.desk.settle()
        assert run.footer == ["go", "open the folder", "home", "help"]
        await run.press("escape")
        ending = await run.answer()
        assert (ending.kind, ending.result) == ("done", run.host.result)
        assert [message.act for message in run.host.left] == [None]


@on_the_desk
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


@on_the_desk
async def test_stopping_before_saving_leaves_no_documents(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("drawn 2", "Recovery guide, checking")
        assert saved(tmp_path) != []
        await run.press("escape")
        await run.wait_to_see("Stopping", "Nothing will be saved.")
        assert run.papers == ["given up", *["empty"] * 5]
        assert run.footer == []

        # The screen stays until the thread has cleaned up.
        await run.press("escape")
        await run.desk.settle()
        assert run.host.busy
        assert not run.answers

        await run.go_on_to("checked 2", "Stopped")
        assert saved(tmp_path) == []
        assert not run.host.busy
        await run.press("escape")
        assert (await run.answer()).kind == "stopped"


@on_the_desk
async def test_a_report_on_its_way_does_not_undo_stopping(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        report = run.host.progress
        assert report is not None
        await run.press("escape")
        await run.wait_to_see("Stopping")
        run.report_again(report)
        await run.desk.settle()
        assert run.sees("Stopping", "Nothing will be saved.")


def files_written(done: int, total: int = 300, **more: object) -> RunProgress:
    return RunProgress(stages=(), files_done=done, files_total=total, **more)


def test_file_counts_reach_the_screen_with_a_pause_between_them() -> None:
    clock, passed = HeldClock(), list[RunProgress]()
    reports = PacedReports(passed.append, clock)

    for done in range(1, 100):
        reports(files_written(done))
    assert [report.files_done for report in passed] == [1]

    clock.now += 0.1
    reports(files_written(100))
    reports(files_written(101))
    assert [report.files_done for report in passed] == [1, 100]


def test_the_last_file_reaches_the_screen_without_a_pause() -> None:
    passed = list[RunProgress]()
    reports = PacedReports(passed.append, HeldClock())

    for done in range(1, 301):
        reports(files_written(done))

    assert [report.files_done for report in passed] == [1, 300]


@pytest.mark.parametrize("change", [{"can_stop": False}, {"stopping": True}, {"checked": 1}])
def test_a_report_that_says_more_than_a_file_count_is_never_left_out(
    change: dict[str, object],
) -> None:
    passed = list[RunProgress]()
    reports = PacedReports(passed.append, HeldClock())

    reports(files_written(1))
    reports(files_written(2))
    reports(files_written(3, **change))
    reports(files_written(3, **change))

    assert passed == [files_written(1), files_written(3, **change), files_written(3, **change)]


def test_each_run_paces_its_own_reports() -> None:
    clock, passed = HeldClock(), list[RunProgress]()
    PacedReports(passed.append, clock)(files_written(1))

    PacedReports(passed.append, clock)(files_written(2))

    assert [report.files_done for report in passed] == [1, 2]


@on_the_desk
async def test_the_end_does_not_wait_until_every_report_is_drawn(tmp_path: Path) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        await run.go_on_to("begin 1", "Backup PDF, preparing")
        handled = len(run.host.said)
        run.report_many_files(1000)
        await run.go_to_the_end()
        assert run.sees("Your backup is ready")
        assert len(run.host.said) - handled < 100


@on_the_desk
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
@on_the_desk
async def test_stop_is_off_while_saving_and_says_so(tmp_path: Path, report_was_late: bool) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        if report_was_late:
            await run.go_on_to("testing", "esc stops and saves nothing")
            (control,) = run.host.controls
            control.begin_commit()
        else:
            await run.go_on_to("saving", "Saving. This can't be stopped now.")
            assert run.footer == []
        await run.press("escape")
        await run.wait_to_see("Making your backup", "Saving. This can't be stopped now.")
        await run.go_on_to("end", "Your backup is ready")
        assert saved(tmp_path) == ["backup-0123456789abcdef"]


@on_the_desk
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
        ending = await run.answer()
        assert ending.kind == "failed_before_saving"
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
    with pytest.raises(LookupError, match="a fault of the desk"):
        run_to_ending(job, reviewed, ExecutionControl(), show)
    assert saved(tmp_path) == []


async def _cover_with_a_question(run: OpenRun) -> None:
    question = Confirm("A question?", "It covers the run.", yes="Yes", no="No")
    run.host.call_later(run.host.push_screen, question)
    await run.wait_to_see("A question?")


@pytest.mark.parametrize("cover", ["a question", "a small window"])
@on_the_desk
async def test_a_run_ends_also_below_something_else(tmp_path: Path, cover: str) -> None:
    async with open_run(held_backup(some_records(tmp_path))) as run:
        await run.start()
        if cover == "a question":
            await _cover_with_a_question(run)
        else:
            await run.desk.resize(80, 24)
        run.run.release()
        await run.desk.until(lambda: not run.host.busy, "the end of the run")
        assert run.host.result is not None
        if cover == "a question":
            await run.press("escape")
        else:
            await run.desk.resize(120, 36)
        await run.wait_to_see("Your backup is ready")


@pytest.mark.parametrize("cancel", [False, True])
@on_the_desk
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


@on_the_desk
async def test_many_papers_can_be_scrolled_during_the_look(tmp_path: Path) -> None:
    state = held_backup(some_records(tmp_path))
    state.set_sheet_count(40)
    async with open_run(state) as run:
        await run.wait_for_look()
        await run.desk.until(lambda: len(run.papers) == 43, "the papers")
        await run.press("tab", "tab", "end")
        await run.wait_to_see("Sheet 40")
        assert isinstance(run.host.screen.focused, VerticalScroll)


def test_a_fault_in_the_run_itself_closes_the_app_with_a_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ended: list[bool] = []

    async def run_until_it_breaks() -> None:
        state = held_backup(some_records(tmp_path), passphrase=PASSPHRASE)
        # Its words for the result can't be made. That is no failure of the backup.
        async with open_run(
            state, job=lambda state: backup_job(state, ends={"no_such_part": ""})
        ) as run:
            await run.start()
            run.run.release()
            await run.desk.until(lambda: run.desk.closed, "the desk to close")
            ended.append(run.ending is None)

    with pytest.raises(WorkerFailed, match="no_such_part"):
        asyncio.run(run_until_it_breaks())
    assert ended == [True]
    report = capsys.readouterr().err
    assert "no_such_part" in report
    assert "ending = run_to_ending(" in report
    assert PASSPHRASE not in report
