"""What the screen may show while a task runs, worked out from what the core sends."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest
from hypothesis import given, settings as run_settings, strategies as st

from ethernity.app.desk.execution.progress import (
    KeyTest,
    PdfPages,
    RunEvents,
    RunProgress,
    SheetPart,
)
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.app.desk.task_types import TaskKey
from ethernity.core.execution_control import ExecutionControl
from ethernity.jobs.shared import events as job
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.events import Event, Phase
from ethernity.jobs.shared.notices import WorkflowNotice

FOLDER = "/home/ada/paper/backup-5ffffa67f89e4309"


def pages(kind: DocumentKind, total: int) -> list[Event]:
    return [job.PageDrawn(kind, page, total) for page in range(total + 1)]


def read_back(kind: DocumentKind, total: int) -> list[Event]:
    return [job.PageChecked(kind, page, total) for page in range(1, total + 1)]


def drawn_and_read_back(kind: DocumentKind, total: int) -> list[Event]:
    return [*pages(kind, total), *read_back(kind, total)]


KEY_IS_BACK = job.KeyCheck.KEY
BACKUP_IS_OPEN = job.KeyCheck.OPEN


def destination(path: str = FOLDER) -> Event:
    return job.Destination(Path(path))


# Events of a backup of two small files with 2 of 3 sheets.
REAL_BACKUP: list[Event] = [
    Phase.CONFIGURATION,
    Phase.INPUT,
    job.FilesRead(1),
    job.FilesRead(2),
    job.FilesRead(0, 2),
    job.FilesRead(1, 2),
    job.LoadedFiles((("a.txt", 10), ("b.txt", 20))),
    Phase.PREPARE,
    Phase.ENCRYPT,
    Phase.SHARD,
    job.QrReduced(512, 504, 504),
    Phase.OUTPUT,
    destination(),
    Phase.RENDER,
    job.Documents(6),
    *drawn_and_read_back("backup", 1),
    job.DocumentDone("backup", 1, 6),
    *drawn_and_read_back("guide", 2),
    job.DocumentDone("guide", 2, 6),
    *drawn_and_read_back("inventory", 2),
    job.DocumentDone("inventory", 3, 6),
    *drawn_and_read_back("sheet", 1),
    job.DocumentDone("sheet", 4, 6, 1, 3),
    *drawn_and_read_back("sheet", 1),
    job.DocumentDone("sheet", 5, 6, 2, 3),
    *drawn_and_read_back("sheet", 1),
    job.DocumentDone("sheet", 6, 6, 3, 3),
    Phase.VERIFY,
    job.SheetRead(1, 2, 1),
    job.SheetRead(2, 2, 2),
    KEY_IS_BACK,
    BACKUP_IS_OPEN,
    destination(),
    Phase.SAVE,
]

PLANNED = (
    DocumentPages(kind="backup", pages=1, codes=3),
    DocumentPages(kind="guide", pages=2),
    DocumentPages(kind="inventory", pages=2),
    *(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in (1, 2, 3)),
)
PLAN = PagePlan(documents=PLANNED, exact=True)

BACKUP_STAGES = ("Read files", "Encrypt backup", "Create and check PDFs", "Test the key", "Save")

# The other tasks were not recorded. These lists were typed from the phase logs of earlier runs,
# without all fields. Whoever writes the stories of a task should record its real events.
OPENED: list[Event] = [
    Phase.SOURCE,
    Phase.SCAN,
    job.Scanned(0),
    job.Scanned(1),
    Phase.AUTHENTICATION,
    Phase.UNLOCK,
]
UPDATE: list[Event] = [
    Phase.RENDER,
    *drawn_and_read_back("backup", 1),
    *drawn_and_read_back("guide", 2),
    Phase.VALIDATE,
    Phase.SCAN,
    job.Scanned(0),
    job.Scanned(1),
    Phase.PUBLISH,
    Phase.SAVE,
]
UPDATE_SHEETS: list[Event] = [
    Phase.OUTPUT,
    Phase.RENDER,
    *(
        event
        for number in (1, 2, 3)
        for event in (
            *drawn_and_read_back("sheet", 1),
            job.DocumentDone("sheet", number, 3, number, 3),
        )
    ),
    destination("/home/ada/paper/update-01-recovery-sheets/replacement-recovery-1c362b335fc771ea"),
    Phase.SAVE,
]
REPLACE: list[Event] = [
    Phase.PLAN,
    *OPENED,
    Phase.GENERATE,
    Phase.OUTPUT,
    Phase.RENDER,
    *UPDATE_SHEETS[2:-2],
    destination(),
    Phase.SAVE,
]
KIT: list[Event] = [
    Phase.PREPARE,
    Phase.OUTPUT,
    Phase.RENDER,
    *pages("kit", 5),
    Phase.VERIFY,
    *read_back("kit", 5),
    Phase.SAVE,
]
RESTORE: list[Event] = [
    Phase.PLAN,
    Phase.CONFIGURATION,
    *OPENED,
    Phase.DECRYPT,
    Phase.WRITE,
    destination("/home/ada/restored"),
    job.FilesWritten(0, 2),
    job.FilesWritten(1, 2),
    job.FilesWritten(2, 2),
    Phase.SAVE,
]
REBUILD: list[Event] = [
    Phase.SOURCE,
    Phase.OUTPUT,
    Phase.CONFIGURATION,
    *REAL_BACKUP[REAL_BACKUP.index(Phase.PREPARE) :],
]


class Run:
    """Sends events the way the core does and keeps everything the screen would get."""

    def __init__(self, task: TaskKey = "backup", **options: object) -> None:
        self.control = ExecutionControl()
        self.seen: list[RunProgress] = []
        self.events = RunEvents(task, self.control, self.seen.append, **options)

    def send(self, events: list[Event]) -> RunProgress:
        for event in events:
            if event is Phase.SAVE:
                self.control.begin_commit()
            self.events(event)
        return self.events.progress


def before(event: Event) -> list[Event]:
    return REAL_BACKUP[: REAL_BACKUP.index(event)]


def test_the_files_that_the_run_loaded_are_kept_the_largest_first() -> None:
    files = (("notes.txt", 12), ("deed.pdf", 3000), ("a.txt", 12))
    run = Run(planned=PLANNED)

    assert run.send([Phase.INPUT, job.FilesRead(1)]).loaded == ()
    progress = run.send([job.LoadedFiles(files)])

    assert progress.loaded == (("deed.pdf", 3000), ("a.txt", 12), ("notes.txt", 12))
    assert run.send([Phase.PREPARE, Phase.ENCRYPT]).loaded == progress.loaded


def test_nothing_has_started_before_the_first_event() -> None:
    progress = Run(planned=PLANNED).events.progress

    assert progress.stages == BACKUP_STAGES
    assert progress.stage_index == -1 and progress.stage is None
    assert progress.pdfs == 6
    assert progress.finished == ()
    assert progress.can_stop
    assert not progress.stopping


def test_a_real_backup_passes_every_stage_in_order() -> None:
    run = Run()
    run.send(REAL_BACKUP)

    reached = list(dict.fromkeys(progress.stage for progress in run.seen))

    assert reached == list(BACKUP_STAGES)
    assert run.seen[-1].stage_index == 4


def test_a_real_backup_ends_with_every_pdf_and_its_real_page_count() -> None:
    progress = Run(planned=PLANNED).send(REAL_BACKUP)

    assert progress.finished == PLANNED
    assert progress.pdfs == 6
    assert progress.document is None
    assert progress.folder == Path(FOLDER)


def test_without_a_plan_the_pdfs_are_found_on_the_way() -> None:
    progress = Run().send(REAL_BACKUP)

    assert [(made.kind, made.pages, made.number) for made in progress.finished] == [
        ("backup", 1, None),
        ("guide", 2, None),
        ("inventory", 2, None),
        ("sheet", 1, 1),
        ("sheet", 1, 2),
        ("sheet", 1, 3),
    ]
    assert progress.pdfs == 6


def test_the_number_of_pdfs_is_unknown_until_the_core_says_it() -> None:
    run = Run()

    assert run.send(before(job.Documents(6))).pdfs is None
    assert run.send([job.Documents(6)]).pdfs == 6


def test_the_next_pdf_is_named_before_its_first_page() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(before(job.PageDrawn("guide", 0, 2)))

    assert progress.document == "guide"
    assert (progress.page, progress.pages) == (0, None)


def test_no_pdf_is_named_before_the_core_begins_with_them() -> None:
    run = Run(planned=PLANNED)

    making_the_folder = run.send(before(Phase.RENDER))
    begun = run.send([Phase.RENDER])

    assert making_the_folder.stage == "Create and check PDFs"
    assert making_the_folder.document is None
    assert (begun.document, begun.pages) == ("backup", None)


@pytest.mark.parametrize(
    ("task", "options", "events", "stage"),
    [
        ("replace_recovery_docs", {"planned": PLANNED[3:]}, REPLACE, "Create and check shards"),
        (
            "add_files",
            {"planned": (*PLANNED[:2], *PLANNED[3:]), "new_sheets": True},
            UPDATE + UPDATE_SHEETS,
            "Make new shards",
        ),
    ],
)
def test_the_first_sheet_is_named_before_its_first_page(
    task: TaskKey, options: dict[str, object], events: list[Event], stage: str
) -> None:
    run = Run(task, **options)

    progress = run.send(events[: events.index(pages("sheet", 1)[0])])

    assert progress.stage == stage
    assert (progress.document, progress.document_number, progress.pages) == ("sheet", 1, None)


def test_a_sheet_is_named_by_its_number() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(before(job.DocumentDone("sheet", 5, 6, 2, 3)))

    assert (progress.document, progress.document_number) == ("sheet", 2)


def test_all_pages_are_drawn_before_a_pdf_is_checked() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(before(job.DocumentDone("guide", 2, 6)))

    assert (progress.document, progress.page, progress.pages) == ("guide", 2, 2)
    assert [made.kind for made in progress.finished] == ["backup"]


def test_a_plan_that_turns_out_wrong_is_no_longer_used() -> None:
    planned = (PLANNED[0], PLANNED[2], PLANNED[1], *PLANNED[3:])
    run = Run(planned=planned)

    after_guide = run.send(before(job.PageDrawn("inventory", 0, 2)))

    assert [made.kind for made in after_guide.finished] == ["backup", "guide"]
    assert after_guide.document is None
    assert after_guide.pdfs == 6


def test_no_stage_ever_goes_back() -> None:
    run = Run()
    run.send(REAL_BACKUP)
    run.send(REAL_BACKUP)

    steps = [progress.stage_index for progress in run.seen]

    assert steps == sorted(steps)


def test_a_plan_for_another_number_of_pdfs_is_no_longer_used() -> None:
    run = Run(planned=PLANNED[:3])

    progress = run.send(before(job.PageDrawn("backup", 0, 1)))

    assert (progress.pdfs, progress.document) == (6, None)


def test_sheets_that_the_core_does_not_count_are_still_told_apart() -> None:
    run = Run()

    progress = run.send([Phase.RENDER, *pages("sheet", 1), *pages("sheet", 1)])

    assert [made.number for made in progress.finished] == [1]
    assert progress.document_number == 2


def test_sheets_that_are_printed_again_keep_their_numbers() -> None:
    again = tuple(
        DocumentPages(kind=kind, pages=1, number=number, total=5)
        for kind, number in (("sheet", 3), ("sheet", 5), ("signing_sheet", 2))
    )
    plan = PagePlan(documents=again, exact=True)
    run = Run("replace_recovery_docs", planned=again)

    run.send(
        [
            *REPLACE[: REPLACE.index(Phase.RENDER) + 1],
            *drawn_and_read_back("sheet", 1),
            job.DocumentDone("sheet", 1, 3, 3, 5),
            *drawn_and_read_back("sheet", 1),
            job.DocumentDone("sheet", 2, 3, 5, 5),
            *drawn_and_read_back("signing_sheet", 1),
            job.DocumentDone("signing_sheet", 3, 3, 2, 5),
            destination(),
            Phase.SAVE,
        ]
    )

    assert run.seen[-1].finished == again
    # The places are there from the first report to the last, and never in between only.
    assert all(progress.papers(plan).follows_plan for progress in run.seen)
    now = [progress.document_number for progress in run.seen if progress.document is not None]
    assert list(dict.fromkeys(now)) == [3, 5, 2]


def test_a_replacement_reports_its_actual_number_even_if_the_plan_is_wrong() -> None:
    planned = DocumentPages(kind="sheet", pages=1, number=1, total=3)
    run = Run("replace_recovery_docs", planned=(planned,))
    progress = run.send(
        [Phase.RENDER, *drawn_and_read_back("sheet", 1), job.DocumentDone("sheet", 1, 1, 5, 7)]
    )
    papers = progress.papers(PagePlan(documents=(planned,), exact=True))

    assert not papers.follows_plan
    assert papers.ordered == (PdfPages(replace(planned, number=5, total=7), 1, 1),)


def test_only_pages_in_the_middle_are_left_out() -> None:
    run = Run(planned=PLANNED)
    run.send(before(job.PageDrawn("guide", 0, 2)))
    run.seen.clear()

    run.send([*pages("guide", 54), job.DocumentDone("guide", 2, 6)])

    assert [(seen.document, seen.page, seen.pages) for seen in run.seen] == [
        ("guide", 0, 54),
        ("guide", 54, 54),
        ("inventory", 0, None),
    ]
    assert run.seen[-1].finished[-1] == DocumentPages(kind="guide", pages=54)


def test_nothing_is_sent_when_nothing_changed() -> None:
    run = Run()
    run.send([Phase.CONFIGURATION])
    run.seen.clear()

    run.send([Phase.INPUT, job.FilesRead(1), Phase.INPUT])

    assert run.seen == []


STAGES_REACHED: dict[str, tuple[TaskKey, dict[str, object], list[Event], list[str]]] = {
    "rebuild": ("rebuild", {}, REBUILD, ["Open backup", *BACKUP_STAGES[1:]]),
    "update": (
        "add_files",
        {},
        UPDATE,
        ["Create and check PDFs", "Read them back", "Save update"],
    ),
    "update with new shards": (
        "add_files",
        {"new_sheets": True},
        UPDATE + UPDATE_SHEETS,
        ["Create and check PDFs", "Read them back", "Save update", "Make new shards"],
    ),
    "replace": (
        "replace_recovery_docs",
        {},
        REPLACE,
        ["Read backup", "Prepare shards", "Create and check shards", "Save"],
    ),
    "kit": ("kit", {}, KIT, ["Prepare", "Create PDF", "Check document", "Save"]),
    "restore": (
        "restore",
        {},
        RESTORE,
        ["Read and verify pages", "Unlock backup", "Prepare files", "Save files"],
    ),
}


@pytest.mark.parametrize(
    ("task", "options", "events", "stages"), STAGES_REACHED.values(), ids=STAGES_REACHED
)
def test_every_task_passes_its_own_stages_and_only_new_backups_have_their_key_tested(
    task: TaskKey, options: dict[str, object], events: list[Event], stages: list[str]
) -> None:
    run = Run(task, **options)
    run.send(events)

    assert list(dict.fromkeys(progress.stage for progress in run.seen)) == stages
    assert run.seen[-1].stage_index == len(run.seen[-1].stages) - 1
    if "Test the key" in stages:
        assert run.seen[-1].test == KeyTest((1, 2), key_is_back=True, backup_is_open=True)
        return

    run.send([job.SheetRead(1, 2, 1), KEY_IS_BACK, BACKUP_IS_OPEN])

    assert not any(progress.testing for progress in run.seen)
    assert key_test(run) == [KeyTest()]


def test_an_update_without_new_sheets_does_not_promise_any() -> None:
    names = Run("add_files").events.progress.stages

    assert names == ("Prepare", "Create and check PDFs", "Read them back", "Save update")


def test_settings_can_not_be_run() -> None:
    with pytest.raises(ValueError, match="settings"):
        Run("settings")


def test_an_update_counts_its_own_pdfs_and_the_new_sheets() -> None:
    progress = Run("add_files", new_sheets=True).send(UPDATE + UPDATE_SHEETS)

    assert [(made.kind, made.pages) for made in progress.finished] == [
        ("backup", 1),
        ("guide", 2),
        ("sheet", 1),
        ("sheet", 1),
        ("sheet", 1),
    ]
    assert progress.pdfs == 5


def test_the_kit_is_finished_only_after_its_check() -> None:
    run = Run("kit")

    while_checking = run.send(KIT[:-1])
    while_saving = run.send(KIT[-1:])

    assert (while_checking.document, while_checking.finished) == ("kit", ())
    assert while_saving.finished == (DocumentPages(kind="kit", pages=5),)


def test_a_restore_counts_files_and_never_backwards() -> None:
    run = Run("restore")
    run.send(RESTORE)

    written = [progress.files_done for progress in run.seen]

    assert written == sorted(written)
    assert (run.seen[-1].files_done, run.seen[-1].files_total) == (2, 2)


def written(done: int) -> Event:
    return job.FilesWritten(done, 300)


def test_file_counts_reach_the_screen_with_a_pause_between_them() -> None:
    now = 0.0
    run = Run("restore", clock=lambda: now)
    run.send([written(done) for done in range(1, 100)])
    assert [report.files_done for report in run.seen] == [1]
    assert run.events.progress.files_done == 99

    now += 0.1
    run.send([written(100), written(101)])
    assert [report.files_done for report in run.seen] == [1, 100]


def test_the_last_file_reaches_the_screen_without_a_pause() -> None:
    run = Run("restore", clock=lambda: 0.0)
    run.send([written(done) for done in range(1, 301)])
    assert [report.files_done for report in run.seen] == [1, 300]


@pytest.mark.parametrize("stopping", [False, True])
def test_a_stop_or_commit_reaches_the_screen_even_while_file_counts_are_paced(
    stopping: bool,
) -> None:
    run = Run("restore", clock=lambda: 0.0)
    run.send([written(1), written(2)])
    if stopping:
        run.control.request_cancel()
    else:
        run.control.begin_commit()
    run.send([written(3)])

    assert [report.files_done for report in run.seen] == [1, 3]
    assert run.seen[-1].stopping is stopping
    assert not run.seen[-1].can_stop


def test_checking_a_page_also_reports_the_latest_count() -> None:
    run = Run(clock=lambda: 0.0)
    run.send([*pages("backup", 1), written(1), written(2), *read_back("backup", 1)])
    assert (run.seen[-1].checked, run.seen[-1].files_done) == (1, 2)


def test_each_run_paces_its_own_reports() -> None:
    first = Run("restore", clock=lambda: 0.0)
    first.send([written(1)])
    second = Run("restore", clock=lambda: 0.0)
    second.send([written(2)])
    assert [report.files_done for report in first.seen + second.seen] == [1, 2]


BROKEN: dict[str, Event] = {
    "a page below zero": job.PageDrawn("backup", -1, 2),
    "more pages than there are": job.PageDrawn("backup", 3, 2),
    "a pdf without pages": job.PageDrawn("backup", 0, 0),
    "more pdfs than there are": job.DocumentDone("sheet", 7, 6),
    "a negative pdf count": job.Documents(-1),
    "a checked page of a document with other pages": job.PageChecked("backup", 1, 9),
    "more checked pages than there are": job.PageChecked("guide", 3, 2),
    "a shard that is number none": job.SheetRead(1, 2, 0),
    "a shard below zero": job.SheetRead(1, 2, -3),
    "more shards than are needed": job.SheetRead(3, 2, 3),
    "more files than there are": job.FilesWritten(3, 2),
}


def assert_changes_nothing(more: dict[str, Event], positions: range) -> None:
    """Send a real backup for each of ``more``, with that event before those at ``positions``."""

    clean = Run(planned=PLANNED)
    clean.send(REAL_BACKUP)

    for name, event in more.items():
        run = Run(planned=PLANNED)
        for position in range(len(REAL_BACKUP) + 1):
            if position in positions:
                progress, seen = run.events.progress, len(run.seen)
                assert run.send([event]) == progress, (name, position)
                assert len(run.seen) == seen, (name, position)
            run.send(REAL_BACKUP[position : position + 1])
        # Also nothing that was kept in silence and shows later.
        assert run.seen == clean.seen, name


def test_a_broken_event_changes_nothing_wherever_it_comes() -> None:
    assert_changes_nothing(BROKEN, range(len(REAL_BACKUP) + 1))


ANY_EVENT = st.sampled_from(
    [
        *REAL_BACKUP,
        *REBUILD,
        *UPDATE,
        *UPDATE_SHEETS,
        *REPLACE,
        *KIT,
        *RESTORE,
        *BROKEN.values(),
    ]
)


@pytest.mark.parametrize(
    "task", ["backup", "rebuild", "add_files", "replace_recovery_docs", "kit", "restore"]
)
@run_settings(deadline=None)
@given(events=st.lists(ANY_EVENT, max_size=40))
def test_whatever_comes_nothing_fails_and_nothing_goes_back(
    task: TaskKey, events: list[Event]
) -> None:
    run = Run(task, planned=PLANNED)
    run.send(events)

    steps = [progress.stage_index for progress in run.seen]
    made = [len(progress.finished) for progress in run.seen]
    assert steps == sorted(steps)
    assert made == sorted(made)
    for earlier, later in pairwise(run.seen):
        assert_the_test_goes_on(earlier, later)
        assert_checked_pages_stay(earlier, later)
    for progress in run.seen:
        assert_nothing_is_ahead(progress)


def assert_the_test_goes_on(earlier: RunProgress, later: RunProgress) -> None:
    before, after = earlier.test, later.test

    assert later.testing >= earlier.testing
    assert after.sheets[: len(before.sheets)] == before.sheets
    assert after.key_is_back >= before.key_is_back
    assert after.backup_is_open >= before.backup_is_open


def assert_checked_pages_stay(earlier: RunProgress, later: RunProgress) -> None:
    def pdf(progress: RunProgress) -> tuple[object, ...]:
        made = len(progress.finished)
        return made, progress.document, progress.document_number, progress.pages

    if pdf(earlier) == pdf(later):
        assert later.checked >= earlier.checked


def assert_nothing_is_ahead(progress: RunProgress) -> None:
    assert 0 <= progress.checked <= (progress.pages or 0)
    assert len(set(progress.test.sheets)) == len(progress.test.sheets)
    assert progress.test.sheets or not progress.test.key_is_back
    assert progress.testing or progress.test == KeyTest()

    printed = progress.papers(PLAN).ordered
    if progress.papers(PLAN).follows_plan:
        assert len(printed) == len(PLANNED)
    for pdf in printed:
        assert 0 <= pdf.drawn <= (pdf.document.pages or 0)
        assert 0 <= pdf.checked <= (pdf.document.pages or 0)
    # Only what is finished or open can have a page at all.
    begun = len(progress.finished) + (progress.document is not None)
    assert not any(pdf.drawn or pdf.checked for pdf in printed[begun:])


def test_a_lost_event_loses_no_other_pdf() -> None:
    for position in range(len(REAL_BACKUP)):
        run = Run(planned=PLANNED)

        progress = run.send([*REAL_BACKUP[:position], *REAL_BACKUP[position + 1 :]])

        assert len(progress.finished) >= 5, position


def test_smaller_codes_are_told_in_plain_words() -> None:
    progress = Run().send([job.QrReduced(1024, 744, 9000)])

    (warning,) = progress.warnings
    assert warning.code == "BACKUP_QR_CHUNK_SIZE_REDUCED"
    assert warning.message == "744 bytes, not 1024. More doesn't fit. It takes more pages."
    assert warning.severity == "warning"


def test_a_backup_that_fits_in_one_code_is_no_reason_to_warn() -> None:
    progress = Run().send(REAL_BACKUP)

    (note,) = progress.warnings
    assert note.severity == "info"


@pytest.mark.parametrize(
    "warning",
    [
        WorkflowNotice("WARNING", "cat: /home/ada/secret", {}),
        WorkflowNotice("/home/ada/secret", "x", {"error": "secret"}),
    ],
)
def test_an_unexpected_warning_is_kept_but_not_repeated_word_for_word(warning: Event) -> None:
    progress = Run().send([warning])

    assert len(progress.warnings) == 1
    assert "secret" not in repr(progress)


def test_warnings_stay_until_the_end() -> None:
    progress = Run().send([job.QrReduced(1024, 744, 9000), *REAL_BACKUP])

    assert len(progress.warnings) == 2


def test_labels_and_hidden_folders_are_never_passed_on() -> None:
    run = Run()
    run.send(REAL_BACKUP)

    shown = repr(run.seen)

    assert "Raw label" not in shown
    assert ".staging" not in shown


def test_a_stop_is_shown_at_once_and_stays() -> None:
    run = Run()
    progress = run.send(before(Phase.RENDER))

    run.control.request_cancel()

    assert progress.as_stopping().stopping
    assert not progress.as_stopping().can_stop
    assert progress.as_stopping().stage_index == progress.stage_index
    # Something was already on its way.
    late = run.send([job.QrReduced(1024, 744, 9000)])
    assert late.stopping
    assert not late.can_stop


def test_a_run_can_not_be_stopped_once_it_is_saving() -> None:
    run = Run()

    assert run.send(REAL_BACKUP[:-1]).can_stop
    assert not run.send(REAL_BACKUP[-1:]).can_stop
    assert not run.seen[-1].stopping


def test_a_run_goes_on_when_the_screen_takes_no_more_news() -> None:
    def refuse(progress: RunProgress) -> bool:
        return False

    events = RunEvents("backup", ExecutionControl(), refuse)
    for event in REAL_BACKUP:
        events(event)

    assert len(events.progress.finished) == 6
    assert not events.publish_failed


def test_a_later_report_cannot_hide_a_fault_of_the_screen() -> None:
    def show(progress: RunProgress) -> None:
        if progress.stage == "Read files":
            raise LookupError("screen broke")

    events = RunEvents("backup", ExecutionControl(), show)
    with pytest.raises(LookupError, match="screen broke"):
        events(Phase.INPUT)
    events(Phase.ENCRYPT)

    assert events.progress.stage == "Encrypt backup"
    assert events.publish_failed


def test_the_folder_is_told_each_time_so_its_state_can_be_noted() -> None:
    told: list[Path] = []
    note: Callable[[Path], None] = told.append

    Run("add_files", new_sheets=True, on_folder=note).send(UPDATE_SHEETS)
    Run(on_folder=note).send(REAL_BACKUP)

    assert [path.name for path in told] == [
        "replacement-recovery-1c362b335fc771ea",
        "backup-5ffffa67f89e4309",
        "backup-5ffffa67f89e4309",
    ]


# The pages that were read back


def test_the_pages_of_a_pdf_are_counted_as_they_are_read_back() -> None:
    run = Run(planned=PLANNED)
    run.send(before(job.PageDrawn("guide", 0, 2)))
    run.seen.clear()

    run.send(drawn_and_read_back("guide", 2))

    assert [(seen.document, seen.page, seen.checked) for seen in run.seen] == [
        ("guide", 0, 0),
        ("guide", 2, 0),
        ("guide", 2, 1),
        ("guide", 2, 2),
    ]


def test_the_next_pdf_starts_without_a_checked_page() -> None:
    run = Run(planned=PLANNED)
    done = job.DocumentDone("guide", 2, 6)

    guide = run.send(before(done))
    inventory = run.send([done])
    begun = run.send(pages("inventory", 2))

    assert (guide.document, guide.checked) == ("guide", 2)
    assert (inventory.document, inventory.checked) == ("inventory", 0)
    assert (begun.document, begun.page, begun.checked) == ("inventory", 2, 0)


@pytest.mark.parametrize("counts_documents", (False, True), ids=("uncounted", "counted"))
def test_a_sheet_starts_without_the_checked_page_of_the_sheet_before(
    counts_documents: bool,
) -> None:
    run = Run()
    done = [job.DocumentDone("sheet", 1, 3, 1, 3)] if counts_documents else []

    first = run.send([Phase.RENDER, *drawn_and_read_back("sheet", 1)])
    second = run.send([*done, *pages("sheet", 1)])

    assert (first.document_number, first.checked) == (1, 1)
    assert (second.document_number, second.page, second.checked) == (2, 1, 0)


def test_a_checked_page_of_another_document_changes_nothing() -> None:
    run = Run(planned=PLANNED)
    drawn = run.send(before(read_back("guide", 2)[0]))

    assert (drawn.document, drawn.page) == ("guide", 2)
    # It has as many pages as the document that is open.
    assert run.send(read_back("inventory", 2)[1:]) == drawn


def test_a_checked_page_of_a_pdf_that_was_not_begun_changes_nothing() -> None:
    run = Run(planned=PLANNED)
    named = run.send(before(job.PageDrawn("backup", 0, 1)))

    assert (named.document, named.pages) == ("backup", None)
    assert run.send(read_back("backup", 1)) == named


def test_checked_pages_never_go_back() -> None:
    run = Run()
    all_checked = run.send([Phase.RENDER, *drawn_and_read_back("guide", 4)])

    assert all_checked.checked == 4
    for report in read_back("guide", 4):
        assert run.send([report]) == all_checked


def test_a_kit_is_open_while_its_pages_are_read_back() -> None:
    run = Run("kit")
    run.send(KIT[:-1])

    counts = [progress.checked for progress in run.seen if progress.stage == "Check document"]

    assert counts == [0, 1, 2, 3, 4, 5]


# The test of the key


def key_test(run: Run) -> list[KeyTest]:
    """Every state of the test that was shown, once."""

    return list(dict.fromkeys(progress.test for progress in run.seen))


def test_the_test_of_a_real_backup_goes_sheet_by_sheet_to_the_open_backup() -> None:
    run = Run(planned=PLANNED)
    run.send(REAL_BACKUP)

    assert key_test(run) == [
        KeyTest(),
        KeyTest(sheets=(1,)),
        KeyTest(sheets=(1, 2)),
        KeyTest(sheets=(1, 2), key_is_back=True),
        KeyTest(sheets=(1, 2), key_is_back=True, backup_is_open=True),
    ]


def test_a_run_tests_from_the_stage_of_the_test_on() -> None:
    run = Run()
    run.send(REAL_BACKUP)

    assert {progress.stage for progress in run.seen if progress.testing} == {
        "Test the key",
        "Save",
    }
    assert not any(
        progress.testing for progress in run.seen if progress.stage not in ("Test the key", "Save")
    )


def test_a_report_before_the_test_changes_nothing() -> None:
    reports = {
        "a shard": job.SheetRead(1, 2, 1),
        "the key": KEY_IS_BACK,
        "the open backup": BACKUP_IS_OPEN,
    }

    assert_changes_nothing(reports, range(REAL_BACKUP.index(Phase.VERIFY) + 1))


def run_at_the_test() -> Run:
    run = Run()
    run.send(before(job.SheetRead(1, 2, 1)))
    return run


def test_a_sheet_opens_nothing_even_when_it_is_the_last_one_needed() -> None:
    progress = run_at_the_test().send([job.SheetRead(1, 1, 1)])

    assert progress.test == KeyTest(sheets=(1,))


def test_sheets_are_kept_in_the_order_they_were_read() -> None:
    progress = run_at_the_test().send([job.SheetRead(1, 2, 3), job.SheetRead(2, 2, 1)])

    assert progress.test.sheets == (3, 1)


def test_a_sheet_that_is_told_twice_was_read_once() -> None:
    run = run_at_the_test()
    once = run.send([job.SheetRead(1, 2, 1)])

    assert run.send([job.SheetRead(2, 2, 1)]) == once


def test_no_sheet_is_read_any_more_once_the_key_is_back() -> None:
    run = run_at_the_test()
    back = run.send([job.SheetRead(1, 1, 1), KEY_IS_BACK])

    assert run.send([job.SheetRead(1, 1, 2)]) == back


def test_a_key_that_no_sheet_gave_is_not_back() -> None:
    progress = run_at_the_test().send([KEY_IS_BACK])

    assert progress.test == KeyTest()


def test_a_backup_without_sheets_opens_without_a_key_that_came_back() -> None:
    progress = run_at_the_test().send([BACKUP_IS_OPEN])

    assert progress.test == KeyTest(backup_is_open=True)


def test_a_test_that_stops_halfway_keeps_what_was_read() -> None:
    run = run_at_the_test()
    progress = run.send([job.SheetRead(1, 2, 1)])

    run.control.request_cancel()
    late = run.send([destination()])

    assert late.stopping and late.testing
    assert late.test == progress.test == KeyTest(sheets=(1,))


@pytest.mark.parametrize(
    ("read", "sheets", "needed", "parts"),
    [
        ((2,), 3, 2, "awaited read spare"),
        ((3, 1), 3, 2, "read spare read"),
        ((7,), 2, 2, "awaited spare"),
    ],
    ids=("one is missing", "enough are read", "one that does not exist"),
)
def test_every_sheet_has_one_part_in_the_test(
    read: tuple[int, ...], sheets: int, needed: int, parts: str
) -> None:
    assert KeyTest(sheets=read).parts(sheets, needed) == tuple(parts.split())


@given(
    order=st.permutations(range(1, 8)),
    read=st.integers(0, 7),
    sheets=st.integers(0, 7),
    needed=st.integers(0, 9),
)
def test_no_sheet_looks_read_before_it_was(
    order: list[int], read: int, sheets: int, needed: int
) -> None:
    numbers = tuple(number for number in order if number <= sheets)[:read]

    parts: tuple[SheetPart, ...] = KeyTest(sheets=numbers).parts(sheets, needed)

    assert len(parts) == sheets
    assert {place for place, part in enumerate(parts, 1) if part == "read"} == set(numbers)
    open_places = sheets - len(numbers)
    awaited = min(open_places, max(0, needed - len(numbers)))
    spare = open_places - awaited
    not_read = [part for part in parts if part != "read"]
    assert not_read == ["awaited"] * awaited + ["spare"] * spare


# The pages of the plan during a run


BACKUP, GUIDE, INVENTORY, *SHEETS = PLANNED


def at(
    *finished: DocumentPages,
    now: DocumentPages | None = None,
    page: int = 0,
    checked: int = 0,
    pdfs: int | None = 6,
) -> RunProgress:
    """A run that has made ``finished`` and is at ``now``, which has that many pages."""

    progress = RunProgress(finished=finished, pdfs=pdfs)
    if now is None:
        return progress
    return replace(
        progress,
        document=now.kind,
        document_number=now.number,
        pages=now.pages,
        page=page,
        checked=checked,
    )


@pytest.mark.parametrize(
    "progress",
    [
        at(),
        at(pdfs=None),
        at(*PLANNED[:4], now=SHEETS[1]),
        at(*PLANNED),
    ],
    ids=(
        "nothing yet",
        "not counted yet",
        "at the second shard",
        "all made",
    ),
)
def test_a_run_that_makes_what_was_counted_follows_the_plan(progress: RunProgress) -> None:
    assert progress.papers(PLAN).follows_plan
    assert len(progress.papers(PLAN).ordered) == 6


@pytest.mark.parametrize(
    "progress",
    [
        at(pdfs=5),
        at(pdfs=7),
        at(*PLANNED, BACKUP, pdfs=None),
        at(*PLANNED, now=BACKUP),
        at(GUIDE),
        at(now=GUIDE),
        at(*PLANNED[:3], SHEETS[1]),
        at(*PLANNED[:3], now=SHEETS[1]),
        at(*PLANNED[:3], now=replace(SHEETS[0], number=None)),
        at(*PLANNED[:3], now=replace(SHEETS[0], kind="signing_sheet")),
    ],
    ids=(
        "fewer pdfs",
        "more pdfs",
        "one too many made",
        "one more after the last",
        "another first",
        "another one now",
        "another shard made",
        "another shard now",
        "a shard without a number",
        "a shard of another kind",
    ),
)
def test_a_run_that_makes_something_else_has_no_places(progress: RunProgress) -> None:
    assert not progress.papers(PLAN).follows_plan
    assert [
        pdf.document.kind for pdf in progress.papers(PLAN).ordered[: len(progress.finished)]
    ] == [paper.kind for paper in progress.finished]


@pytest.mark.parametrize("uncounted", range(6))
def test_a_plan_that_is_not_counted_has_no_places(uncounted: int) -> None:
    documents = tuple(
        replace(document, pages=None) if index == uncounted else document
        for index, document in enumerate(PLANNED)
    )
    plan = PagePlan(documents=documents, exact=False)

    # Also not once the PDF that was not counted is made: the places would appear all at once.
    for progress in (at(), at(BACKUP), at(*PLANNED)):
        assert not progress.papers(plan).follows_plan
        assert len(progress.papers(plan).ordered) == len(PLANNED)


def test_an_empty_plan_has_no_places() -> None:
    plan = PagePlan(documents=(), exact=True)

    assert not at(pdfs=None).papers(plan).follows_plan
    assert at(pdfs=0).papers(plan).ordered == ()


def test_finished_open_and_waiting_pdfs_are_told_apart() -> None:
    progress = at(BACKUP, now=GUIDE, page=2, checked=1)

    assert progress.papers(PLAN).ordered == (
        PdfPages(BACKUP, drawn=1, checked=1),
        PdfPages(GUIDE, drawn=2, checked=1),
        PdfPages(INVENTORY),
        *(PdfPages(sheet) for sheet in SHEETS),
    )


def test_a_pdf_that_is_named_and_not_begun_has_its_planned_places() -> None:
    progress = at(BACKUP, now=replace(GUIDE, pages=None))

    assert progress.papers(PLAN).ordered[1] == PdfPages(GUIDE)


def test_a_stop_keeps_finished_pdfs_and_discards_the_partly_checked_one() -> None:
    progress = at(BACKUP, now=GUIDE, page=2, checked=1)
    papers = progress.papers(PLAN, stopped=True)

    assert papers.ordered[0] == PdfPages(BACKUP, drawn=1, checked=1)
    assert papers.ordered[1:] == tuple(PdfPages(paper) for paper in PLANNED[1:])


@pytest.mark.parametrize("real", (1, 5))
def test_a_pdf_with_other_pages_than_were_counted_keeps_its_place(real: int) -> None:
    guide = replace(GUIDE, pages=real)

    now = at(BACKUP, now=guide, page=1, checked=1).papers(PLAN).ordered
    then = at(BACKUP, guide, now=INVENTORY).papers(PLAN).ordered

    assert [pdf.document.kind for pdf in now] == [document.kind for document in PLANNED]
    assert now[1] == PdfPages(guide, drawn=1, checked=1)
    assert then[1] == PdfPages(guide, drawn=real, checked=real)
    assert then[2:] == tuple(PdfPages(document) for document in PLANNED[2:])


def test_a_made_pdf_keeps_what_the_plan_knows_of_it() -> None:
    """The run doesn't tell how many codes a backup has, or how many sheets there are."""

    bare = [replace(document, codes=None, total=None) for document in PLANNED]

    assert at(*bare).papers(PLAN).ordered == tuple(
        PdfPages(document, document.pages or 0, document.pages or 0) for document in PLANNED
    )


def test_a_real_backup_fills_its_places_page_by_page() -> None:
    run = Run(planned=PLANNED)
    run.send(REAL_BACKUP)

    printed = [progress.papers(PLAN).ordered for progress in run.seen]

    assert all(len(pdfs) == 6 for pdfs in printed)
    white = [[pdf.checked for pdf in pdfs] for pdfs in printed]
    assert white[0] == [0] * 6
    assert white[-1] == [1, 2, 2, 1, 1, 1]
    # One page more at a time, and none before it was drawn.
    totals = [sum(counts) for counts in white]
    assert {later - earlier for earlier, later in pairwise(totals)} == {0, 1}
    assert all(pdf.checked <= pdf.drawn for pdfs in printed for pdf in pdfs)
    for earlier, later in pairwise(white):
        assert all(now >= then for then, now in zip(earlier, later, strict=True))


def test_sheets_that_are_not_all_there_wait_in_their_order() -> None:
    """The original is opened with those sheets that were loaded, and not with all of them."""

    assert KeyTest().parts_of((2, 3, 5), needed=2) == ("awaited", "awaited", "spare")
    assert KeyTest((2,)).parts_of((2, 3, 5), needed=2) == ("read", "awaited", "spare")


def test_a_run_that_leaves_its_plan_loses_its_places() -> None:
    documents = (BACKUP, INVENTORY, GUIDE, *SHEETS)
    plan = PagePlan(documents=documents, exact=True)
    run = Run(planned=documents)

    follows = run.send(before(job.PageDrawn("guide", 0, 2)))
    begun = run.send(pages("guide", 2))

    assert follows.papers(plan).follows_plan
    assert not begun.papers(plan).follows_plan
    assert begun.papers(plan).ordered[1].document == GUIDE
