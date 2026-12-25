"""What the screen may show while a task runs, worked out from what the core sends."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given, settings as run_settings, strategies as st

from ethernity.core.execution_control import ExecutionControl
from ethernity.tasks.page_plan import DocumentPages
from ethernity.tasks.run_progress import RunEvents, RunProgress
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
    *pages("main", 1),
    checked(1, 6, "qr_document", "qr_document.pdf"),
    *pages("recovery", 2),
    checked(2, 6, "recovery_document", "recovery_document.pdf"),
    *pages("kit_index", 2),
    checked(3, 6, "recovery_kit_index", "recovery_kit_index.pdf"),
    *pages("shard", 1),
    checked(4, 6, "shard_document", "shard-5ffffa67f89e4309-1-of-3.pdf"),
    *pages("shard", 1),
    checked(5, 6, "shard_document", "shard-5ffffa67f89e4309-2-of-3.pdf"),
    *pages("shard", 1),
    checked(6, 6, "shard_document", "shard-5ffffa67f89e4309-3-of-3.pdf"),
    phase("verify"),
    destination(),
    phase("save"),
]

PLANNED = (
    DocumentPages(kind="backup", pages=1, codes=3),
    DocumentPages(kind="guide", pages=2),
    DocumentPages(kind="inventory", pages=2),
    *(DocumentPages(kind="sheet", pages=1, number=number, total=3) for number in (1, 2, 3)),
)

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
    *pages("main", 1),
    *pages("recovery", 2),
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
            *pages("shard", 1),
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
        ("replace_recovery_docs", {"planned": PLANNED[3:]}, REPLACE, "Create and check sheets"),
        (
            "add_files",
            {"planned": (*PLANNED[:2], *PLANNED[3:]), "new_sheets": True},
            UPDATE + UPDATE_SHEETS,
            "Make new sheets",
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
    "update with new sheets": (
        "add_files",
        {"new_sheets": True},
        UPDATE + UPDATE_SHEETS,
        ["Create and check PDFs", "Read them back", "Save update", "Make new sheets"],
    ),
    "replace": (
        "replace_recovery_docs",
        {},
        REPLACE,
        ["Read backup", "Prepare sheets", "Create and check sheets", "Save"],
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

    assert warning.message.startswith("There are no signing-key sheets")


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
