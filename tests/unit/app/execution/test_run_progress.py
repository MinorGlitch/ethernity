"""What can be claimed about readback, verification and saving as a run progresses."""

from __future__ import annotations

from pathlib import Path

import pytest

from ethernity.app.desk.execution.outcome import SaveWatch
from ethernity.app.desk.execution.progress import KeyTest, PdfPages, RunEvents, RunProgress
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.shared import events as job
from ethernity.jobs.shared.events import Phase
from ethernity.jobs.shared.notices import WorkflowNotice


def test_only_read_back_pages_count_and_a_stop_discards_the_incomplete_pdf() -> None:
    main = DocumentPages(kind="backup", pages=1, codes=3)
    guide = DocumentPages(kind="guide", pages=2)
    plan = PagePlan(documents=(main, guide), exact=True)
    events = RunEvents("backup", ExecutionControl(), lambda _: None, planned=plan.documents)
    events(Phase.RENDER)
    events(job.PageDrawn("backup", 1, 1))
    events(job.PageChecked("backup", 1, 1))
    # Even if the first completion report is lost, the next PDF starts unchecked.
    events(job.PageDrawn("guide", 3, 3))
    assert events.progress.finished == (main,)
    assert events.progress.checked == 0

    events(job.PageChecked("guide", 2, 3))
    events(job.PageChecked("guide", 1, 3))
    events(job.PageChecked("guide", 4, 3))
    events(job.PageChecked("backup", 3, 3))
    events(job.PageChecked("guide", 3, 4))
    papers = events.progress.papers(plan)
    assert papers.follows_plan
    assert papers.ordered[1] == PdfPages(DocumentPages(kind="guide", pages=3), drawn=3, checked=2)
    stopped = events.progress.papers(plan, stopped=True)
    assert stopped.ordered == (PdfPages(main, 1, 1), PdfPages(guide))


def test_unplanned_pdfs_supersede_the_preview() -> None:
    plan = PagePlan(documents=(DocumentPages(kind="backup", pages=1),), exact=True)
    events = RunEvents("backup", ExecutionControl(), lambda _: None, planned=plan.documents)
    events(Phase.RENDER)
    events(job.Documents(2))
    events(job.PageDrawn("guide", 1, 1))
    events(job.DocumentDone("guide", 1, 2))

    papers = events.progress.papers(plan)
    assert not papers.follows_plan
    assert events.progress.pdfs == 2
    assert [pdf.document.kind for pdf in papers.ordered] == ["guide"]


def test_reprints_keep_their_numbers_until_the_job_reports_a_different_sheet() -> None:
    sheets = tuple(DocumentPages(kind="sheet", pages=1, number=n, total=7) for n in (3, 5))
    plan = PagePlan(documents=sheets, exact=True)
    events = RunEvents("replace_recovery_docs", ExecutionControl(), lambda _: None, planned=sheets)
    events(Phase.RENDER)
    assert events.progress.document_number == 3
    events(job.PageDrawn("sheet", 1, 1))
    events(job.PageChecked("sheet", 1, 1))
    events(job.DocumentDone("sheet", 1, 2, 3, 7))
    assert events.progress.document_number == 5
    assert events.progress.checked == 0
    assert events.progress.papers(plan).follows_plan

    events(job.PageDrawn("sheet", 1, 1))
    events(job.DocumentDone("sheet", 2, 2, 6, 7))
    papers = events.progress.papers(plan)
    assert not papers.follows_plan
    assert [pdf.document.number for pdf in papers.ordered] == [3, 6]


def test_an_update_stays_saved_and_uncancellable_during_replacement_printing(
    tmp_path: Path,
) -> None:
    update, sheets = tmp_path / "update", tmp_path / "shards"
    watch = SaveWatch(update)
    control = ExecutionControl()
    events = RunEvents(
        "add_files", control, lambda _: None, new_sheets=True, on_folder=watch.expect
    )
    events(Phase.RENDER)
    events(job.PageDrawn("backup", 1, 1))
    events(job.PageDrawn("guide", 1, 1))
    events(Phase.VALIDATE)
    events(Phase.SCAN)
    events(Phase.PUBLISH)
    control.begin_commit()
    events(Phase.SAVE)
    update.mkdir()
    (update / "backup.pdf").touch()

    events(Phase.RENDER)
    events(job.PageDrawn("sheet", 1, 1))
    events(job.DocumentDone("sheet", 1, 3, 1, 3))
    events(job.Destination(sheets))
    assert events.progress.pdfs == 5
    assert [pdf.kind for pdf in events.progress.finished] == ["backup", "guide", "sheet"]
    assert not events.progress.testing and not events.progress.can_stop
    assert watch.after() == "there"


def test_repeated_destination_is_checked_again_before_commit(tmp_path: Path) -> None:
    watch = SaveWatch()
    events = RunEvents("backup", ExecutionControl(), lambda _: None, on_folder=watch.expect)
    destination = tmp_path / "backup"
    events(job.Destination(destination))
    destination.mkdir()
    (destination / "someone-elses.pdf").touch()
    events(job.Destination(destination))
    assert watch.after() == "nothing"


def test_a_kit_is_checked_as_one_pdf_without_claiming_to_have_opened_a_backup() -> None:
    events = RunEvents("kit", ExecutionControl(), lambda _: None)
    events(Phase.RENDER)
    events(job.PageDrawn("kit", 2, 2))
    events(Phase.VERIFY)
    events(job.PageChecked("kit", 1, 2))
    assert not events.progress.finished
    assert events.progress.checked == 1
    assert not events.progress.testing
    events(job.PageChecked("kit", 2, 2))
    events(Phase.SAVE)
    assert events.progress.finished == (DocumentPages(kind="kit", pages=2),)


def test_verification_counts_only_distinct_shards_read_during_the_test() -> None:
    events = RunEvents("rebuild", ExecutionControl(), lambda _: None)
    events(Phase.RENDER)
    events(job.SheetRead(1, 2, 2))
    events(job.KeyCheck.OPEN)
    events(Phase.VERIFY)
    assert events.progress.test == KeyTest()
    events(job.SheetRead(1, 2, 5))
    events(job.SheetRead(2, 2, 5))
    events(job.SheetRead(2, 2, 0))
    assert events.progress.test.parts_of((2, 3, 5), needed=2) == ("awaited", "spare", "read")
    assert events.progress.test.parts(2, needed=2) == ("awaited", "spare")
    events(job.SheetRead(2, 2, 2))
    events(job.KeyCheck.KEY)
    events(job.SheetRead(1, 2, 3))
    assert events.progress.test == KeyTest(sheets=(5, 2), key_is_back=True)


def test_a_backup_without_shards_opens_without_a_reconstructed_key() -> None:
    events = RunEvents("backup", ExecutionControl(), lambda _: None)
    events(job.LoadedFiles((("notes.txt", 12), ("deed.pdf", 3000), ("a.txt", 12))))
    events(Phase.VERIFY)
    events(job.KeyCheck.KEY)
    events(job.KeyCheck.OPEN)
    assert events.progress.test == KeyTest(backup_is_open=True)
    assert events.progress.loaded == (("deed.pdf", 3000), ("a.txt", 12), ("notes.txt", 12))


@pytest.mark.parametrize("stopping", [False, True])
def test_throttling_never_delays_a_stop_or_commit(stopping: bool) -> None:
    control = ExecutionControl()
    seen: list[RunProgress] = []
    events = RunEvents("restore", control, seen.append, clock=lambda: 0.0)
    for count in range(1, 100):
        events(job.FilesWritten(count, 300))
    assert len(seen) < 99
    assert events.progress.files_done == 99

    if stopping:
        control.request_cancel()
    else:
        control.begin_commit()
    events(job.FilesWritten(100, 300))
    assert seen[-1].files_done == 100
    assert seen[-1].stopping is stopping
    assert not seen[-1].can_stop
    if not stopping:
        events(job.FilesWritten(300, 300))
        assert seen[-1].files_done == seen[-1].files_total == 300


def test_raw_notice_labels_and_details_do_not_reach_the_screen() -> None:
    seen: list[RunProgress] = []
    events = RunEvents("backup", ExecutionControl(), seen.append)
    events(WorkflowNotice("WARNING", "cat: /home/ada/secret", {}))
    events(WorkflowNotice("/home/ada/secret", "Raw label", {"error": ".staging/secret"}))
    assert len(seen[-1].warnings) == 2
    assert "secret" not in repr(seen) and "Raw label" not in repr(seen)


def test_screen_refusal_is_harmless_but_a_later_report_cannot_hide_a_fault() -> None:
    def show(progress: RunProgress) -> bool:
        if progress.stage == "Read files":
            raise LookupError("screen broke")
        return False

    events = RunEvents("backup", ExecutionControl(), show)
    events(job.Documents(3))
    assert events.progress.pdfs == 3 and not events.publish_failed
    with pytest.raises(LookupError, match="screen broke"):
        events(Phase.INPUT)
    events(Phase.ENCRYPT)
    assert events.publish_failed
