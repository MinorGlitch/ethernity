"""What Rebuild makes of an opened backup, what it asks first, and how many pages come out."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest
from pypdf import PdfReader

from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.opening.backup_snapshot import SourceForm
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    LoadedVersion,
    OpenBackup,
    OpenBackupSnapshot,
    read_backup,
)
from ethernity.app.desk.panels.rebuild_facts import (
    BACKUP_NOT_READ,
    DOES_NOT_FIT,
    PAGES_NOT_COUNTED,
    TOO_LARGE,
    NewSheets,
    RebuildCount,
    RebuiltContents,
    check_rebuild_folder,
    count_rebuild,
    documents_to_rebuild,
    left_out_note,
    read_contents,
    rebuild_choices,
    rebuild_count_key,
    rebuild_preview,
    rebuild_readiness,
    rebuild_to_run,
    rebuilt_names,
    sheets_to_make,
    step_rebuild_choice,
)
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan
from ethernity.config._toml_support import load_toml
from ethernity.formats.manifest import BackupFile, BackupManifest
from ethernity.jobs.rebuild.request import RebuildRequest
from ethernity.jobs.rebuild.service import rebuild
from ethernity.jobs.shared.issues import TaskIssue
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.recovery.recovery_inputs import CheckedSheet
from tests.support.backups import (
    PASSPHRASE,
    SETTINGS,
    small_backup,
    updates_on_another,
    write_scans,
)

ORIGINAL, MIDDLE, NEWEST = "aa" * 32, "bb" * 32, "cc" * 32
SNAPSHOT = OpenBackupSnapshot(
    phase="open",
    form="folder",
    documents=3,
    signatures="verified",
    sealed=False,
    newest_works=True,
    by_passphrase=True,
    versions=tuple(
        LoadedVersion(
            index=index,
            name=f"update {index:02}" if index else "original",
            state="usable",
            fingerprint=fingerprint,
            is_newest=fingerprint == NEWEST,
        )
        for index, fingerprint in enumerate((ORIGINAL, MIDDLE, NEWEST))
    ),
)
THREE_PDFS = PagePlan(
    documents=(
        DocumentPages(kind="backup", pages=9),
        DocumentPages(kind="guide", pages=2),
        DocumentPages(kind="inventory", pages=1),
    ),
    exact=False,
)


def sheets(
    of: str = ORIGINAL, *, needed: int = 2, total: int = 3, **facts: object
) -> tuple[CheckedSheet, ...]:
    """Enough recovery sheets of one document, among the pages unless ``file`` says otherwise."""

    usual = CheckedSheet(
        file=None,
        kind="passphrase",
        needed=needed,
        total=total,
        fits=True,
        words="",
        belongs_to=of,
    )
    return tuple(replace(usual, number=number, **facts) for number in range(1, needed + 1))


def with_sheets(*found: CheckedSheet, **facts: object) -> OpenBackupSnapshot:
    return replace(SNAPSHOT, sheets=found, **facts)


def saved_settings() -> SettingsTaskState:
    return SettingsTaskState.from_current(SETTINGS)


def opened(folder: Path) -> OpenBackup:
    backup = OpenBackup()
    backup.load(BackupSource("folder", (folder,)))
    backup.use_passphrase(PASSPHRASE)
    reading = backup.reading()
    backup.store(reading, read_backup(reading))
    backup.say_newest_is_last()
    return backup


# Sheets


def test_sheets_in_the_folder_give_new_ones_also_when_a_passphrase_opened_the_backup() -> None:
    assert sheets_to_make(with_sheets(*sheets())).recovery is not None
    assert not sheets_to_make(with_sheets(*sheets())).passphrase_is_printed


def test_without_sheets_the_passphrase_is_printed() -> None:
    assert sheets_to_make(SNAPSHOT) == NewSheets()
    assert sheets_to_make(SNAPSHOT).passphrase_is_printed


def test_sheets_that_wait_beside_a_passphrase_give_none() -> None:
    loaded = sheets(file=Path("/home/ada/sheet.png"))

    assert sheets_to_make(with_sheets(*loaded)).passphrase_is_printed
    assert not sheets_to_make(with_sheets(*loaded, by_passphrase=False)).passphrase_is_printed


def test_sheets_of_the_newest_update_count_more_than_those_of_the_original() -> None:
    both = with_sheets(*sheets(), *sheets(NEWEST, needed=3, total=5))

    quorum = sheets_to_make(both).recovery

    assert quorum is not None
    assert (quorum.required, quorum.total) == (3, 5)


def test_sheets_of_an_update_in_between_give_none() -> None:
    between = with_sheets(*sheets(MIDDLE))

    assert sheets_to_make(between).passphrase_is_printed
    # The reasons against a rebuild follow the same rule as the warning on the panel.
    assert between.rebuild_prints_passphrase


def test_signing_key_sheets_are_made_again_but_not_for_a_sealed_backup() -> None:
    found = (*sheets(), *sheets(kind="signing_key"))

    assert sheets_to_make(with_sheets(*found)).signing_key is not None
    assert sheets_to_make(with_sheets(*found, sealed=True)).signing_key is None


# A real backup, with sheets that no version needs any more


def test_a_real_rebuild_makes_what_was_counted(tmp_path: Path) -> None:
    backup = small_backup(updates=2)
    # Sheets of an update that is not the newest: the core makes no new ones from them.
    pages = write_scans(tmp_path / "old", backup=backup.signed, sheet=backup.sheets(of=1))
    held, settings = opened(pages), saved_settings()
    state = RebuildRequest(design="archive")
    held.activate("rebuild", state)
    snapshot = held.snapshot
    assert snapshot is not None

    run = rebuild_to_run(state, tmp_path)
    key = rebuild_count_key(state, snapshot, settings)
    contents = read_contents(run)
    with patch("ethernity.config.load.load_toml", wraps=load_toml) as read:
        count = count_rebuild(run, snapshot, contents)
    read.assert_called_once()
    result = rebuild(run)

    assert count.problem is None and count.plan is not None
    made = {path.name: PdfReader(path) for path in result.output_paths}
    assert len(made) == count.plan.pdfs
    assert sorted(len(pdf.pages) for pdf in made.values()) == sorted(
        document.pages or 0 for document in count.plan.documents
    )
    printed = "".join(page.extract_text() for pdf in made.values() for page in pdf.pages)
    assert sheets_to_make(snapshot).passphrase_is_printed
    assert "marmalade" in printed.lower()
    assert PASSPHRASE not in repr((count, key, read_contents(run)))


def test_a_real_rebuild_leaves_out_the_files_that_the_newest_version_lacks(tmp_path: Path) -> None:
    # Updates 02 and 03 were made without update 01, which added a photo.
    forked = [frame for document in updates_on_another() for frame in document.signed]
    pages = write_scans(tmp_path / "old", backup=small_backup(updates=1).signed, fork=forked)
    held, state = opened(pages), RebuildRequest()
    held.activate("rebuild", state)
    snapshot = held.snapshot
    assert snapshot is not None and snapshot.newest is not None

    rebuilt = {file.path for file in read_contents(state).files}

    earlier = {path for version in snapshot.versions[:-1] for path, _ in version.files}
    assert earlier - rebuilt == set(snapshot.newest.lacking) == {"photos/a.jpg"}
    assert rebuilt == {path for path, _ in snapshot.newest.files}
    assert left_out_note(snapshot) == "1 file of an earlier version will be left out."


def test_a_kept_size_belongs_to_the_version_that_was_read(tmp_path: Path) -> None:
    """The pages on the disk can be those of another version than the snapshot tells."""

    held = opened(write_scans(tmp_path / "old", backup=small_backup().signed))
    state = RebuildRequest()
    held.activate("rebuild", state)
    snapshot = held.snapshot
    assert snapshot is not None
    contents, kept = read_contents(state), KeptSize()
    first = count_rebuild(state, snapshot, contents, kept=kept)
    much = (BackupFile("photo.bin", Random(1).randbytes(12_000), 1),)
    other = replace(contents, files=much, fingerprint="0" * 64)

    found = count_rebuild(state, snapshot, other, kept=kept)

    assert found == count_rebuild(state, snapshot, other) != first


# What is made


def test_rebuild_checks_sheet_fit_and_inventory_without_counting_sheets() -> None:
    state = RebuildRequest(config_path=SETTINGS, design="sentinel")
    snapshot = with_sheets(*sheets(), *sheets(kind="signing_key"))
    contents = RebuiltContents(
        NEWEST,
        BackupManifest(created_at=0, signing_seed=bytes(32), files=()),
        (BackupFile("note.txt", b"note", 1),),
        PASSPHRASE,
    )

    count = count_rebuild(state, snapshot, contents)

    assert count.problem is None and count.plan is not None
    assert [doc.kind for doc in count.plan.documents] == ["backup", "guide", "inventory"]
    assert count.plan.documents[-1].pages == 3
    too_long = replace(contents, passphrase="z" * 4000)
    assert count_rebuild(state, snapshot, too_long) == RebuildCount(problem=DOES_NOT_FIT)


def test_new_sheets_are_named_without_a_number() -> None:
    state = RebuildRequest(design="archive")
    snapshot = with_sheets(*sheets(), *sheets(kind="signing_key"))

    plan = documents_to_rebuild(state)
    rows, documents = rebuild_preview(plan, sheets_to_make(snapshot), counting=False)
    assert documents == (
        *plan.documents,
        DocumentPages(kind="sheet", pages=None, number=1),
        DocumentPages(kind="signing_sheet", pages=None, number=1),
    )

    assert [(row.name, row.pages) for row in rows] == [
        ("Backup", None),
        ("Recovery guide", None),
        ("New shards", None),
        ("New signing-key shards", None),
    ]


def test_the_paper_with_the_passphrase_is_named() -> None:
    counted = replace(THREE_PDFS.documents[0], codes=34)
    plan = replace(THREE_PDFS, documents=(counted, *THREE_PDFS.documents[1:]))
    rows, documents = rebuild_preview(plan, NewSheets(), counting=False)
    assert documents == THREE_PDFS.documents
    assert plan.documents[0].codes == 34

    assert [(row.name, row.chip) for row in rows] == [
        ("Backup", ""),
        ("Guide with", "passphrase"),
        ("Inventory", ""),
    ]
    assert rebuilt_names(NewSheets()) == {"guide": "Guide with passphrase"}


# Going on


def ready(
    snapshot: OpenBackupSnapshot = SNAPSHOT,
    *,
    agreed: bool = True,
    plan: PagePlan | None = THREE_PDFS,
    asks_newest: bool = False,
    folder: TaskIssue | None = None,
    problem: TaskIssue | None = None,
):
    state = RebuildRequest()
    if agreed:
        state.agree_to_print_passphrase(snapshot.newest.fingerprint if snapshot.newest else None)
    count = RebuildCount(plan=plan, problem=problem)
    return rebuild_readiness(state, snapshot, count, asks_newest=asks_newest, folder_check=folder)


def test_it_asks_about_the_newest_version_and_about_the_passphrase() -> None:
    both = ready(agreed=False, asks_newest=True)

    assert (both.words, both.kind, both.blocks) == ("2 questions left", "asks", True)
    assert ready(agreed=False).words == "1 question left"
    assert ready(asks_newest=True).words == "1 question left"
    assert ready(with_sheets(*sheets()), agreed=False).kind == "ready"


def test_the_answer_is_for_one_newest_version() -> None:
    state = RebuildRequest()
    state.agree_to_print_passphrase(NEWEST)

    assert state.may_print_passphrase(NEWEST)
    assert not state.may_print_passphrase("dd" * 32)
    assert not state.may_print_passphrase(None)


def test_it_says_how_many_pages_come_out() -> None:
    assert ready().words == "3 PDFs, about 12 pages"
    assert ready(with_sheets(*sheets())).words == "About 12 pages and new shards"
    counting = ready(plan=None)
    assert (counting.words, counting.kind, counting.blocks) == ("Counting pages", "counting", False)


def test_a_locked_backup_says_what_is_missing() -> None:
    locked = ready(replace(SNAPSHOT, phase="locked"))

    assert (locked.words, locked.blocks) == ("Unlock it first", True)


@pytest.mark.parametrize("form", ["text", "text_file", "export"])
def test_text_and_exported_codes_can_not_be_rebuilt(form: SourceForm) -> None:
    loaded = ready(replace(SNAPSHOT, form=form))

    assert (loaded.words, loaded.blocks) == ("Load the pages as files to rebuild.", True)


def test_a_folder_or_a_design_that_does_not_do_stops_it() -> None:
    issue = TaskIssue(code="X", message="this folder is read-only", section="output")
    folder = ready(folder=issue)
    design = ready(plan=None, problem=TaskIssue(code="X", message="Doesn't fit", section="print"))

    assert folder.way_out is not None and folder.way_out.key == "change_folder"
    assert (design.kind, design.blocks) == ("wrong", True)


@pytest.mark.parametrize(
    ("problem", "again"),
    [
        (BACKUP_NOT_READ, True),
        (PAGES_NOT_COUNTED, True),
        (DOES_NOT_FIT, False),
        (TOO_LARGE, False),
    ],
    ids=lambda value: getattr(value, "code", None),
)
def test_pages_without_a_count_say_what_helps(problem: TaskIssue, again: bool) -> None:
    told = ready(plan=None, problem=problem)

    assert (told.words, told.kind, told.blocks) == (problem.message, "wrong", True)
    assert told.detail
    assert RebuildCount(problem=problem).can_be_tried_again is again


def test_it_can_not_save_into_the_old_backup(tmp_path: Path) -> None:
    old = tmp_path / "old"
    old.mkdir()
    state = RebuildRequest(backup_folder=old)

    issue = check_rebuild_folder(state, old / "new")

    assert issue is not None and issue.severity == "error"
    assert check_rebuild_folder(state, tmp_path) is None


def test_the_usual_folder_is_no_work_to_lose(tmp_path: Path) -> None:
    state = RebuildRequest()

    run = rebuild_to_run(state, tmp_path)

    assert run.output_dir == tmp_path
    assert held_work({"rebuild": state}, saved_settings()) == ()


# Options


def test_the_density_goes_up_and_down_and_back_to_the_saved_one() -> None:
    state, backup, settings = RebuildRequest(), OpenBackup(), saved_settings()

    def density():
        rows = rebuild_choices(state, backup, settings)
        return next(row for row in rows if row.key == "qr_chunk_size")

    usual = density()
    assert not usual.changed
    assert step_rebuild_choice(state, "qr_chunk_size", -1, settings) is None
    assert (density().changed, density().hint) == (True, "More pages, easier to scan")
    assert step_rebuild_choice(state, "qr_chunk_size", 1, settings) is None
    assert density() == usual
    assert state.qr_chunk_size is None


def test_the_signatures_can_come_from_a_file_of_their_own(tmp_path: Path) -> None:
    state, backup, settings = RebuildRequest(), OpenBackup(), saved_settings()
    backup.load(BackupSource("folder", (tmp_path,)))
    assert rebuild_choices(state, backup, settings)[0].value == "the backup"

    backup.use_signatures(text=tmp_path / "signatures.txt")

    row = rebuild_choices(state, backup, settings)[0]
    assert (row.kind, row.changed) == ("pick", True)
    assert "signatures.txt" in row.value


def test_the_design_and_the_paper_go_round() -> None:
    state = RebuildRequest(design="archive", paper_size="A4")

    settings = SettingsTaskState(options={"render_styles": ("archive", "forge", "sentinel")})
    step_print_choice(state, settings, "design", -1)
    step_print_choice(state, settings, "paper_size", 1)

    assert (state.design, state.paper_size) == ("sentinel", "LETTER")
