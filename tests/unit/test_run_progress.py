"""What the screen may show while a task runs, worked out from what the core sends."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest
from hypothesis import given, settings as run_settings, strategies as st

from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.page_plan import DocumentPages, PagePlan
from ethernity.tasks.run_progress import KeyTest, PdfPages, RunEvents, RunProgress, SheetPart
from ethernity.tasks.task_types import TaskKey

Event = tuple[str, dict[str, object]]

FOLDER = "/home/ada/paper/backup-5ffffa67f89e4309"
STAGING = "/home/ada/paper/.staging-backup-5ffffa67f89e4309-gu5zc18k"


def phase(name: str, label: str = "Raw label of the core") -> Event:
    return "phase", {"id": name, "label": label}


def counted(name: str, current: int, total: int | None, unit: str, **details: object) -> Event:
    return "progress", {
        "phase": name,
        "current": current,
        "total": total,
        "unit": unit,
        "label": None,
        "details": details,
    }


def pages(document_type: str, total: int) -> list[Event]:
    return [
        counted("render", page, total, "pages", document_type=document_type)
        for page in range(total + 1)
    ]


def read_back(document_type: str, total: int) -> list[Event]:
    return [
        counted("render", page, total, "checked pages", document_type=document_type)
        for page in range(1, total + 1)
    ]


def drawn_and_read_back(document_type: str, total: int) -> list[Event]:
    return [*pages(document_type, total), *read_back(document_type, total)]


def sheet_read(count: int, needed: int, **details: object) -> Event:
    return counted("verify", count, needed, "sheets", **details)


KEY_IS_BACK = counted("verify", 1, 1, "keys")
BACKUP_IS_OPEN = counted("verify", 1, 1, "backups")


def checked(number: int, total: int, kind: str, name: str) -> Event:
    event, payload = counted(
        "render", number, total, "documents", kind=kind, path=f"{STAGING}/{name}"
    )
    return event, payload | {"label": f"Rendered {name}"}


def destination(path: str = FOLDER) -> Event:
    return "destination", {"path": path}


def smaller_codes(asked: object, used: object) -> Event:
    return "warning", {
        "code": "BACKUP_QR_CHUNK_SIZE_REDUCED",
        "message": (
            f"Requested QR chunk size ({asked} bytes) was reduced to {used} bytes to fit "
            "current QR settings."
        ),
        "details": {"requested_chunk_size": asked, "effective_chunk_size": used},
    }


# Recorded from a real backup of two small files with 2 of 3 sheets. Only the paths and most labels
# were replaced.
# The checked pages and the test of the key were added from a later recording.
REAL_BACKUP: list[Event] = [
    phase("configuration"),
    phase("input"),
    counted("input", 1, None, "files"),
    counted("input", 2, None, "files"),
    counted("input", 0, 2, "files"),
    counted("input", 1, 2, "files"),
    counted("input", 2, 2, "files", input_origin="directory", input_roots=["files"]),
    phase("backup"),
    phase("prepare"),
    counted("prepare", 1, 1, "step", input_count=2, manifest_file_count=2, payload_bytes=1250),
    phase("encrypt"),
    counted("encrypt", 1, 1, "step", ciphertext_bytes=504),
    phase("shard"),
    counted("shard", 3, 3, "documents", passphrase_shards=3, signing_key_shards=0),
    smaller_codes(512, 504),
    phase("output"),
    destination(),
    phase("render"),
    counted("render", 0, 6, "documents"),
    *drawn_and_read_back("main", 1),
    checked(1, 6, "qr_document", "qr_document.pdf"),
    *drawn_and_read_back("recovery", 2),
    checked(2, 6, "recovery_document", "recovery_document.pdf"),
    *drawn_and_read_back("kit_index", 2),
    checked(3, 6, "recovery_kit_index", "recovery_kit_index.pdf"),
    *drawn_and_read_back("shard", 1),
    checked(4, 6, "shard_document", "shard-5ffffa67f89e4309-1-of-3.pdf"),
    *drawn_and_read_back("shard", 1),
    checked(5, 6, "shard_document", "shard-5ffffa67f89e4309-2-of-3.pdf"),
    *drawn_and_read_back("shard", 1),
    checked(6, 6, "shard_document", "shard-5ffffa67f89e4309-3-of-3.pdf"),
    phase("verify"),
    sheet_read(1, 2, shard=1),
    sheet_read(2, 2, shard=2),
    KEY_IS_BACK,
    BACKUP_IS_OPEN,
    destination(),
    phase("save"),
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
OPENED = [
    phase("source"),
    phase("scan"),
    counted("scan", 0, None, "documents"),
    counted("scan", 1, None, "documents"),
    phase("authentication"),
    phase("unlock"),
]
UPDATE: list[Event] = [
    phase("render"),
    *drawn_and_read_back("main", 1),
    *drawn_and_read_back("recovery", 2),
    counted("render", 1, 1, "step"),
    phase("validate"),
    phase("scan"),
    counted("scan", 0, None, "documents"),
    counted("scan", 1, None, "documents"),
    counted("validate", 1, 1, "step"),
    phase("publish"),
    phase("save"),
    counted("publish", 1, 1, "step"),
]
UPDATE_SHEETS: list[Event] = [
    phase("output"),
    counted("generate", 1, 1, "step"),
    phase("render"),
    *(
        event
        for number in (1, 2, 3)
        for event in (
            *drawn_and_read_back("shard", 1),
            checked(number, 3, "shard_document", f"shard-{number}-of-3.pdf"),
        )
    ),
    destination("/home/ada/paper/update-01-recovery-sheets/replacement-recovery-1c362b335fc771ea"),
    phase("save"),
]
REPLACE: list[Event] = [
    phase("plan"),
    *OPENED,
    counted("plan", 1, 1, "step"),
    phase("generate"),
    phase("output"),
    counted("generate", 1, 1, "step"),
    phase("render"),
    *UPDATE_SHEETS[3:-2],
    destination(),
    phase("save"),
]
KIT: list[Event] = [
    phase("prepare"),
    phase("output"),
    phase("render"),
    *pages("kit", 5),
    phase("verify"),
    *read_back("kit", 5),
    phase("save"),
]
RESTORE: list[Event] = [
    phase("plan"),
    phase("configuration"),
    *OPENED,
    counted("plan", 1, 1, "step"),
    phase("decrypt"),
    counted("decrypt", 1, 1, "step"),
    phase("write"),
    destination("/home/ada/restored"),
    counted("write", 0, 2, "files"),
    counted("write", 1, 2, "files"),
    counted("write", 2, 2, "files"),
    phase("save"),
    counted("write", 1, 2, "files", output_path="/home/ada/restored/a.pdf"),
    ("file", {"kind": "recovered_file", "path": "/home/ada/restored/a.pdf", "details": {}}),
    counted("write", 2, 2, "files", output_path="/home/ada/restored/b.txt"),
    ("file", {"kind": "recovered_file", "path": "/home/ada/restored/b.txt", "details": {}}),
]
REBUILD: list[Event] = [
    phase("source"),
    phase("output"),
    phase("configuration"),
    *REAL_BACKUP[8:],
]


class Run:
    """Sends events the way the core does and keeps everything the screen would get."""

    def __init__(self, task: TaskKey = "backup", **options: object) -> None:
        self.control = ExecutionControl()
        self.seen: list[RunProgress] = []
        self.events = RunEvents(task, self.control, self.seen.append, **options)

    def send(self, events: list[Event]) -> RunProgress:
        for name, payload in events:
            if name == "phase" and payload.get("id") == "save":
                self.control.begin_commit()
            self.events.emit(name, **payload)
        return self.events.progress


def states(progress: RunProgress) -> tuple[str, ...]:
    return tuple(stage.state for stage in progress.stages)


def before(event: Event) -> list[Event]:
    return REAL_BACKUP[: REAL_BACKUP.index(event)]


def furthest(progress: RunProgress) -> int:
    return sum(("waiting", "running", "done").index(stage.state) for stage in progress.stages)


def test_the_files_that_the_run_loaded_are_kept_the_largest_first() -> None:
    files = (("notes.txt", 12), ("deed.pdf", 3000), ("a.txt", 12))
    run = Run(planned=PLANNED)

    assert run.send([phase("input"), counted("input", 1, None, "files")]).loaded == ()
    progress = run.send([counted("input", 3, 3, "files", input_origin="mixed", files=files)])

    assert progress.loaded == (("deed.pdf", 3000), ("a.txt", 12), ("notes.txt", 12))
    assert run.send([phase("prepare"), phase("encrypt")]).loaded == progress.loaded


@pytest.mark.parametrize("told", [None, "deed.pdf", 3, [("deed.pdf",)], [("deed.pdf", -1)], [3]])
def test_a_report_of_loaded_files_that_makes_no_sense_names_none(told: object) -> None:
    progress = Run(planned=PLANNED).send([counted("input", 1, 1, "files", files=told)])

    assert progress.loaded == ()


def test_nothing_has_started_before_the_first_event() -> None:
    progress = Run(planned=PLANNED).events.progress

    assert tuple(stage.name for stage in progress.stages) == BACKUP_STAGES
    assert states(progress) == ("waiting",) * 5
    assert progress.pdfs == 6
    assert progress.finished == ()
    assert progress.can_stop
    assert not progress.stopping


def test_a_real_backup_passes_every_stage_in_order() -> None:
    run = Run()
    run.send(REAL_BACKUP)

    reached = list(dict.fromkeys(progress.stage for progress in run.seen))

    assert reached == list(BACKUP_STAGES)
    assert states(run.seen[-1]) == ("done", "done", "done", "done", "running")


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

    assert run.send(before(counted("render", 0, 6, "documents"))).pdfs is None
    assert run.send([counted("render", 0, 6, "documents")]).pdfs == 6


def test_the_next_pdf_is_named_before_its_first_page() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(before(counted("render", 0, 2, "pages", document_type="recovery")))

    assert progress.document == "guide"
    assert (progress.page, progress.pages) == (0, None)


def test_no_pdf_is_named_before_the_core_begins_with_them() -> None:
    run = Run(planned=PLANNED)

    making_the_folder = run.send(before(phase("render")))
    begun = run.send([phase("render")])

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

    progress = run.send(events[: events.index(pages("shard", 1)[0])])

    assert progress.stage == stage
    assert (progress.document, progress.document_number, progress.pages) == ("sheet", 1, None)


def test_a_sheet_is_named_by_its_number() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(
        before(checked(5, 6, "shard_document", "shard-5ffffa67f89e4309-2-of-3.pdf"))
    )

    assert (progress.document, progress.document_number) == ("sheet", 2)


def test_all_pages_are_drawn_before_a_pdf_is_checked() -> None:
    run = Run(planned=PLANNED)

    progress = run.send(before(checked(2, 6, "recovery_document", "recovery_document.pdf")))

    assert (progress.document, progress.page, progress.pages) == ("guide", 2, 2)
    assert [made.kind for made in progress.finished] == ["backup"]


def test_a_plan_that_turns_out_wrong_is_no_longer_used() -> None:
    planned = (PLANNED[0], PLANNED[2], PLANNED[1], *PLANNED[3:])
    run = Run(planned=planned)

    after_guide = run.send(before(counted("render", 0, 2, "pages", document_type="kit_index")))

    assert [made.kind for made in after_guide.finished] == ["backup", "guide"]
    assert after_guide.document is None
    assert after_guide.pdfs == 6


def test_no_stage_ever_goes_back() -> None:
    run = Run()
    run.send(REAL_BACKUP)
    run.send(REAL_BACKUP)

    steps = [furthest(progress) for progress in run.seen]

    assert steps == sorted(steps)


def test_a_plan_for_another_number_of_pdfs_is_no_longer_used() -> None:
    run = Run(planned=PLANNED[:3])

    progress = run.send(before(counted("render", 0, 1, "pages", document_type="main")))

    assert (progress.pdfs, progress.document) == (6, None)


def test_sheets_that_the_core_does_not_count_are_still_told_apart() -> None:
    run = Run()

    progress = run.send([phase("render"), *pages("shard", 1), *pages("shard", 1)])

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
            *REPLACE[: REPLACE.index(phase("render")) + 1],
            *drawn_and_read_back("shard", 1),
            checked(1, 3, "shard_document", "shard-5ffffa67f89e4309-3-of-5.pdf"),
            *drawn_and_read_back("shard", 1),
            checked(2, 3, "shard_document", "shard-5ffffa67f89e4309-5-of-5.pdf"),
            *drawn_and_read_back("signing_key_shard", 1),
            checked(3, 3, "signing_key_shard_document", "signing-key-shard-2-of-5.pdf"),
            destination(),
            phase("save"),
        ]
    )

    assert run.seen[-1].finished == again
    # The places are there from the first report to the last, and never in between only.
    assert all(progress.follows(plan) for progress in run.seen)
    now = [progress.document_number for progress in run.seen if progress.document is not None]
    assert list(dict.fromkeys(now)) == [3, 5, 2]


def test_only_pages_in_the_middle_are_left_out() -> None:
    run = Run(planned=PLANNED)
    run.send(before(counted("render", 0, 2, "pages", document_type="recovery")))
    run.seen.clear()

    run.send([*pages("recovery", 54), checked(2, 6, "recovery_document", "guide.pdf")])

    assert [(seen.document, seen.page, seen.pages) for seen in run.seen] == [
        ("guide", 0, 54),
        ("guide", 54, 54),
        ("inventory", 0, None),
    ]
    assert run.seen[-1].finished[-1] == DocumentPages(kind="guide", pages=54)


def test_nothing_is_sent_when_nothing_changed() -> None:
    run = Run()
    run.send([phase("configuration")])
    run.seen.clear()

    run.send([phase("input"), counted("input", 1, None, "files"), phase("backup")])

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
def test_every_task_passes_its_own_stages(
    task: TaskKey, options: dict[str, object], events: list[Event], stages: list[str]
) -> None:
    run = Run(task, **options)
    run.send(events)

    assert list(dict.fromkeys(progress.stage for progress in run.seen)) == stages
    assert states(run.seen[-1])[-1] == "running"


def test_an_update_without_new_sheets_does_not_promise_any() -> None:
    names = [stage.name for stage in Run("add_files").events.progress.stages]

    assert names == ["Prepare", "Create and check PDFs", "Read them back", "Save update"]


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


BROKEN: dict[str, Event] = {
    "unknown event": ("celebrate", {"id": "save"}),
    "phase without a name": ("phase", {}),
    "phase with a number for a name": ("phase", {"id": 4, "label": None}),
    "phase with a list for a name": ("phase", {"id": ["save"]}),
    "phase nobody knows": phase("teleport"),
    "progress without anything": ("progress", {}),
    "progress without details": (
        "progress",
        {"phase": "render", "current": 1, "total": 2, "unit": "pages"},
    ),
    "details that are not a mapping": (
        "progress",
        {"phase": "render", "current": 1, "total": 2, "unit": "pages", "details": ["main"]},
    ),
    "a list for a phase and a unit": (
        "progress",
        {"phase": ["render"], "current": 1, "total": 2, "unit": ["pages"], "details": {}},
    ),
    "true for a page number": counted("render", True, 2, "pages", document_type="main"),
    "words for a page number": (
        "progress",
        {
            "phase": "render",
            "current": "1",
            "total": "2",
            "unit": "pages",
            "details": {"document_type": "main"},
        },
    ),
    "a page below zero": counted("render", -1, 2, "pages", document_type="main"),
    "more pages than there are": counted("render", 3, 2, "pages", document_type="main"),
    "no page total": counted("render", 1, None, "pages", document_type="main"),
    "a pdf without pages": counted("render", 0, 0, "pages", document_type="main"),
    "a document nobody knows": counted("render", 0, 2, "pages", document_type="poster"),
    "a document type that is no text": counted("render", 0, 2, "pages", document_type=["main"]),
    "a finished pdf nobody knows": counted("render", 1, 6, "documents", kind="poster"),
    "a finished pdf without a kind": counted("render", 1, 6, "documents"),
    "more pdfs than there are": counted("render", 7, 6, "documents", kind="shard_document"),
    "no pdf total": counted("render", 0, None, "documents"),
    "a checked page of a document nobody knows": counted(
        "render", 1, 1, "checked pages", document_type="poster"
    ),
    "a checked page of no document": counted("render", 1, 1, "checked pages"),
    "a checked page of a document with other pages": counted(
        "render", 1, 9, "checked pages", document_type="main"
    ),
    "more checked pages than there are": counted(
        "render", 3, 2, "checked pages", document_type="recovery"
    ),
    "no total of checked pages": counted("render", 1, None, "checked pages", document_type="main"),
    "true for a checked page": counted("render", True, 1, "checked pages", document_type="main"),
    "a shard without a number": sheet_read(1, 2),
    "true for the number of a shard": sheet_read(1, 2, shard=True),
    "a word for the number of a shard": sheet_read(1, 2, shard="3"),
    "a shard that is number none": sheet_read(1, 2, shard=0),
    "a shard below zero": sheet_read(1, 2, shard=-3),
    "more shards than are needed": sheet_read(3, 2, shard=3),
    "a shard nobody knows how many are needed of": counted("verify", 1, None, "sheets", shard=3),
    "a shard that is told by another phase": counted("render", 1, 2, "sheets", shard=3),
    "a part of the test nobody knows": counted("verify", 1, 1, "wishes"),
    "files without a total": counted("write", 1, None, "files"),
    "a folder without a path": ("destination", {}),
    "a folder that is no text": ("destination", {"path": 7}),
    "an empty folder": ("destination", {"path": ""}),
}


@pytest.mark.parametrize("broken", BROKEN.values(), ids=BROKEN)
def test_a_broken_event_changes_nothing_wherever_it_comes(broken: Event) -> None:
    clean = Run(planned=PLANNED)
    clean.send(REAL_BACKUP)

    for position in range(len(REAL_BACKUP) + 1):
        run = Run(planned=PLANNED)
        run.send([*REAL_BACKUP[:position], broken, *REAL_BACKUP[position:]])

        assert run.seen == clean.seen, position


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

    steps = [furthest(progress) for progress in run.seen]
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

    printed = progress.printed(PLAN)
    assert len(printed) == (len(PLANNED) if progress.follows(PLAN) else 0)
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
    encrypted = counted("encrypt", 1, 1, "step", ciphertext_bytes=9000)

    progress = Run().send([encrypted, smaller_codes(1024, 744)])

    (warning,) = progress.warnings
    assert warning.code == "BACKUP_QR_CHUNK_SIZE_REDUCED"
    assert warning.message == "744 bytes, not 1024. More doesn't fit. It takes more pages."
    assert warning.severity == "warning"


def test_missing_signing_key_sheets_are_told() -> None:
    event = ("warning", {"code": "BACKUP_SIGNING_KEY_SHARDING_DISABLED", "message": "x"})

    (warning,) = Run().send([event]).warnings

    assert warning.message.startswith("There are no signing-key shards")


def test_a_backup_that_fits_in_one_code_is_no_reason_to_warn() -> None:
    progress = Run().send(REAL_BACKUP)

    (note,) = progress.warnings
    assert note.severity == "info"


@pytest.mark.parametrize(
    "warning",
    [
        ("warning", {"code": "WARNING", "message": "cat: /home/ada/secret", "details": {}}),
        ("warning", {"code": "/home/ada/secret", "message": "x", "details": {"error": "secret"}}),
        ("warning", {"code": None, "message": None, "details": None}),
        ("warning", {"message": "/home/ada/secret"}),
        smaller_codes("secret", None),
    ],
)
def test_an_unexpected_warning_is_kept_but_not_repeated_word_for_word(warning: Event) -> None:
    progress = Run().send([warning])

    assert len(progress.warnings) == 1
    assert "secret" not in repr(progress)


def test_warnings_stay_until_the_end() -> None:
    progress = Run().send([smaller_codes(1024, 744), *REAL_BACKUP])

    assert len(progress.warnings) == 2


def test_labels_and_hidden_folders_are_never_passed_on() -> None:
    run = Run()
    run.send(REAL_BACKUP)

    shown = repr(run.seen)

    assert "Raw label" not in shown
    assert ".staging" not in shown


def test_a_stop_is_shown_at_once_and_stays() -> None:
    run = Run()
    progress = run.send(before(phase("render")))

    run.control.request_cancel()

    assert progress.as_stopping().stopping
    assert not progress.as_stopping().can_stop
    assert progress.as_stopping().stages == progress.stages
    # Something was already on its way.
    late = run.send([smaller_codes(1024, 744)])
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
    for name, payload in REAL_BACKUP:
        events.emit(name, **payload)

    assert len(events.progress.finished) == 6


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
    run.send(before(counted("render", 0, 2, "pages", document_type="recovery")))
    run.seen.clear()

    run.send(drawn_and_read_back("recovery", 2))

    assert [(seen.document, seen.page, seen.checked) for seen in run.seen] == [
        ("guide", 0, 0),
        ("guide", 2, 0),
        ("guide", 2, 1),
        ("guide", 2, 2),
    ]


def test_the_next_pdf_starts_without_a_checked_page() -> None:
    run = Run(planned=PLANNED)
    done = checked(2, 6, "recovery_document", "recovery_document.pdf")

    guide = run.send(before(done))
    inventory = run.send([done])
    begun = run.send(pages("kit_index", 2))

    assert (guide.document, guide.checked) == ("guide", 2)
    assert (inventory.document, inventory.checked) == ("inventory", 0)
    assert (begun.document, begun.page, begun.checked) == ("inventory", 2, 0)


@pytest.mark.parametrize("counts_documents", (False, True), ids=("uncounted", "counted"))
def test_a_sheet_starts_without_the_checked_page_of_the_sheet_before(
    counts_documents: bool,
) -> None:
    run = Run()
    done = [checked(1, 3, "shard_document", "shard-1-of-3.pdf")] if counts_documents else []

    first = run.send([phase("render"), *drawn_and_read_back("shard", 1)])
    second = run.send([*done, *pages("shard", 1)])

    assert (first.document_number, first.checked) == (1, 1)
    assert (second.document_number, second.page, second.checked) == (2, 1, 0)


@pytest.mark.parametrize(
    "report",
    [
        counted("render", 2, 2, "checked pages", document_type="kit_index"),
        counted("render", 1, 1, "checked pages", document_type="main"),
        counted("render", 2, 3, "checked pages", document_type="recovery"),
    ],
    ids=("another document", "the document before", "another number of pages"),
)
def test_a_checked_page_of_something_else_changes_nothing(report: Event) -> None:
    run = Run(planned=PLANNED)
    drawn = run.send(before(read_back("recovery", 2)[0]))

    assert (drawn.document, drawn.page) == ("guide", 2)
    assert run.send([report]) == drawn


def test_a_checked_page_of_a_pdf_that_was_not_begun_changes_nothing() -> None:
    run = Run(planned=PLANNED)
    named = run.send(before(counted("render", 0, 1, "pages", document_type="main")))

    assert (named.document, named.pages) == ("backup", None)
    assert run.send(read_back("main", 1)) == named


def test_checked_pages_never_go_back() -> None:
    run = Run()
    all_checked = run.send([phase("render"), *drawn_and_read_back("recovery", 4)])

    assert all_checked.checked == 4
    for report in read_back("recovery", 4):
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


@pytest.mark.parametrize(
    ("task", "options", "events"),
    [
        (task, options, events)
        for name, (task, options, events, _) in STAGES_REACHED.items()
        if name != "rebuild"
    ],
    ids=[name for name in STAGES_REACHED if name != "rebuild"],
)
def test_only_a_new_backup_has_its_key_tested(
    task: TaskKey, options: dict[str, object], events: list[Event]
) -> None:
    run = Run(task, **options)
    run.send(events)
    run.send([sheet_read(1, 2, shard=1), KEY_IS_BACK, BACKUP_IS_OPEN])

    assert not any(progress.testing for progress in run.seen)
    assert key_test(run) == [KeyTest()]


def test_a_rebuilt_backup_has_its_key_tested_too() -> None:
    progress = Run("rebuild").send(REBUILD)

    assert progress.test == KeyTest((1, 2), key_is_back=True, backup_is_open=True)


@pytest.mark.parametrize("report", (sheet_read(1, 2, shard=1), KEY_IS_BACK, BACKUP_IS_OPEN))
def test_a_report_before_the_test_changes_nothing(report: Event) -> None:
    clean = Run(planned=PLANNED)
    clean.send(REAL_BACKUP)

    for position in range(REAL_BACKUP.index(phase("verify")) + 1):
        run = Run(planned=PLANNED)
        run.send([*REAL_BACKUP[:position], report, *REAL_BACKUP[position:]])

        assert run.seen == clean.seen, position


def run_at_the_test() -> Run:
    run = Run()
    run.send(before(sheet_read(1, 2, shard=1)))
    return run


def test_a_sheet_opens_nothing_even_when_it_is_the_last_one_needed() -> None:
    progress = run_at_the_test().send([sheet_read(1, 1, shard=1)])

    assert progress.test == KeyTest(sheets=(1,))


def test_sheets_are_kept_in_the_order_they_were_read() -> None:
    progress = run_at_the_test().send([sheet_read(1, 2, shard=3), sheet_read(2, 2, shard=1)])

    assert progress.test.sheets == (3, 1)


def test_a_sheet_that_is_told_twice_was_read_once() -> None:
    run = run_at_the_test()
    once = run.send([sheet_read(1, 2, shard=1)])

    assert run.send([sheet_read(2, 2, shard=1)]) == once


def test_no_sheet_is_read_any_more_once_the_key_is_back() -> None:
    run = run_at_the_test()
    back = run.send([sheet_read(1, 1, shard=1), KEY_IS_BACK])

    assert run.send([sheet_read(1, 1, shard=2)]) == back


def test_a_key_that_no_sheet_gave_is_not_back() -> None:
    progress = run_at_the_test().send([KEY_IS_BACK])

    assert progress.test == KeyTest()


def test_a_backup_without_sheets_opens_without_a_key_that_came_back() -> None:
    progress = run_at_the_test().send([BACKUP_IS_OPEN])

    assert progress.test == KeyTest(backup_is_open=True)


def test_a_test_that_stops_halfway_keeps_what_was_read() -> None:
    run = run_at_the_test()
    progress = run.send([sheet_read(1, 2, shard=1)])

    run.control.request_cancel()
    late = run.send([destination()])

    assert late.stopping and late.testing
    assert late.test == progress.test == KeyTest(sheets=(1,))


@pytest.mark.parametrize(
    ("read", "sheets", "needed", "parts"),
    [
        ((), 3, 2, "awaited awaited spare"),
        ((1,), 3, 2, "read awaited spare"),
        ((1, 2), 3, 2, "read read spare"),
        ((2,), 3, 2, "awaited read spare"),
        ((3,), 3, 2, "awaited spare read"),
        ((3, 1), 3, 2, "read spare read"),
        ((1, 2, 3), 3, 2, "read read read"),
        ((1, 2), 2, 1, "read read"),
        ((), 2, 2, "awaited awaited"),
        ((), 1, 1, "awaited"),
        ((), 3, 0, "spare spare spare"),
        ((2,), 3, 0, "spare read spare"),
        ((), 2, 5, "awaited awaited"),
        ((7,), 2, 2, "awaited spare"),
        ((), 0, 2, ""),
        ((), 0, 0, ""),
    ],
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
    assert parts.count("awaited") == min(open_places, max(0, needed - len(numbers)))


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

    progress = RunProgress(stages=(), finished=finished, pdfs=pdfs)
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
        at(now=BACKUP),
        at(now=replace(BACKUP, pages=None)),
        at(BACKUP, now=GUIDE, page=1),
        at(BACKUP, now=replace(GUIDE, pages=7), page=1),
        at(replace(BACKUP, pages=3), GUIDE, now=INVENTORY),
        at(*PLANNED[:4], now=SHEETS[1]),
        at(*PLANNED),
    ],
    ids=(
        "nothing yet",
        "not counted yet",
        "at the first",
        "at the first that has no pages yet",
        "at the second",
        "at one with more pages",
        "after one with more pages",
        "at the second shard",
        "all made",
    ),
)
def test_a_run_that_makes_what_was_counted_follows_the_plan(progress: RunProgress) -> None:
    assert progress.follows(PLAN)
    assert len(progress.printed(PLAN)) == 6


@pytest.mark.parametrize(
    "progress",
    [
        at(pdfs=5),
        at(pdfs=7),
        at(*PLANNED, BACKUP, pdfs=None),
        at(*PLANNED, now=BACKUP),
        at(GUIDE),
        at(BACKUP, INVENTORY, now=GUIDE),
        at(now=GUIDE),
        at(BACKUP, now=INVENTORY),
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
        "another order",
        "another one now",
        "one left out",
        "another shard made",
        "another shard now",
        "a shard without a number",
        "a shard of another kind",
    ),
)
def test_a_run_that_makes_something_else_has_no_places(progress: RunProgress) -> None:
    assert not progress.follows(PLAN)
    assert progress.printed(PLAN) == ()


@pytest.mark.parametrize("uncounted", range(6))
def test_a_plan_that_is_not_counted_has_no_places(uncounted: int) -> None:
    documents = tuple(
        replace(document, pages=None) if index == uncounted else document
        for index, document in enumerate(PLANNED)
    )
    plan = PagePlan(documents=documents, exact=False)

    # Also not once the PDF that was not counted is made: the places would appear all at once.
    for progress in (at(), at(BACKUP), at(*PLANNED)):
        assert not progress.follows(plan)
        assert progress.printed(plan) == ()


def test_an_empty_plan_has_no_places() -> None:
    plan = PagePlan(documents=(), exact=True)

    assert not at(pdfs=None).follows(plan)
    assert at(pdfs=0).printed(plan) == ()


def test_finished_open_and_waiting_pdfs_are_told_apart() -> None:
    progress = at(BACKUP, now=GUIDE, page=2, checked=1)

    assert progress.printed(PLAN) == (
        PdfPages(BACKUP, drawn=1, checked=1),
        PdfPages(GUIDE, drawn=2, checked=1),
        PdfPages(INVENTORY),
        *(PdfPages(sheet) for sheet in SHEETS),
    )


def test_a_pdf_that_is_named_and_not_begun_has_its_planned_places() -> None:
    progress = at(BACKUP, now=replace(GUIDE, pages=None))

    assert progress.printed(PLAN)[1] == PdfPages(GUIDE)


@pytest.mark.parametrize("real", (1, 5))
def test_a_pdf_with_other_pages_than_were_counted_keeps_its_place(real: int) -> None:
    guide = replace(GUIDE, pages=real)

    now = at(BACKUP, now=guide, page=1, checked=1).printed(PLAN)
    then = at(BACKUP, guide, now=INVENTORY).printed(PLAN)

    assert [pdf.document.kind for pdf in now] == [document.kind for document in PLANNED]
    assert now[1] == PdfPages(guide, drawn=1, checked=1)
    assert then[1] == PdfPages(guide, drawn=real, checked=real)
    assert then[2:] == tuple(PdfPages(document) for document in PLANNED[2:])


def test_a_made_pdf_keeps_what_the_plan_knows_of_it() -> None:
    """The run doesn't tell how many codes a backup has, or how many sheets there are."""

    bare = [replace(document, codes=None, total=None) for document in PLANNED]

    assert at(*bare).printed(PLAN) == tuple(
        PdfPages(document, document.pages or 0, document.pages or 0) for document in PLANNED
    )


def test_a_real_backup_fills_its_places_page_by_page() -> None:
    run = Run(planned=PLANNED)
    run.send(REAL_BACKUP)

    printed = [progress.printed(PLAN) for progress in run.seen]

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

    follows = run.send(before(counted("render", 0, 2, "pages", document_type="recovery")))
    begun = run.send(pages("recovery", 2))

    assert follows.follows(plan)
    assert begun.printed(plan) == ()
