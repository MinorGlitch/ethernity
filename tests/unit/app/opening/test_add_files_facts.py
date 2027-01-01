"""What Add files offers for an opened backup, and what it hands to the run."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from pypdf import PdfReader

from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    OpenBackup,
    OpenBackupSnapshot,
    read_backup,
)
from ethernity.app.desk.panels.add_choices import sheet_choices, step_update_choice, update_options
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    check_update_folder,
    count_update,
    measure_update,
    update_documents,
    update_folder,
    update_readiness,
    update_rows,
    update_to_run,
)
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import print_choices, step_print_choice
from ethernity.app.desk.printing.page_plan import DocumentPages, PagePlan, PagesDoNotFit
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import add_files, prepare_review
from ethernity.jobs.shared.defaults import state_from_saved_defaults
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.doc_types import DOC_TYPE_SHARD
from tests.support.backups import FILES, PASSPHRASE, small_backup, write_codes

SETTINGS = SettingsTaskState.from_current(DEFAULT_CONFIG_PATH)


def opened(path: Path) -> OpenBackup:
    backup = OpenBackup()
    backup.load(BackupSource("export", (path,)))
    backup.use_passphrase(PASSPHRASE)
    reading = backup.reading()
    backup.store(reading, read_backup(reading))
    return backup


@pytest.fixture(scope="module")
def pages(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """An original with two updates."""

    path = tmp_path_factory.mktemp("updated") / "codes.txt"
    write_codes(path, small_backup(updates=2).signed)
    return path


@pytest.fixture(scope="module")
def shared_backup(pages: Path) -> OpenBackup:
    """The backup that all tests share. ``backup`` takes back what a test answered about it."""

    return opened(pages)


@pytest.fixture
def backup(shared_backup: OpenBackup) -> OpenBackup:
    shared_backup.forget_answer()
    return shared_backup


@pytest.fixture
def new_files(tmp_path: Path) -> Iterator[Path]:
    folder = tmp_path / "records"
    (folder / "receipts").mkdir(parents=True)
    (folder / "tax.pdf").write_bytes(b"tax" * 100)
    (folder / "receipts/a.png").write_bytes(b"a" * 50)
    (folder / "receipts/b.png").write_bytes(b"b" * 70)
    yield folder


def snapshot_of(backup: OpenBackup) -> OpenBackupSnapshot:
    assert backup.snapshot is not None
    return backup.snapshot


def task(backup: OpenBackup, *paths: Path, answered: bool = True) -> AddFilesRequest:
    if answered:
        backup.say_newest_is_last()
    state = AddFilesRequest(config_path=DEFAULT_CONFIG_PATH)
    backup.activate("add_files", state)
    assert state.add_new_files(paths) is None
    return state


def counted(state: AddFilesRequest, backup: OpenBackup) -> UpdateCount:
    return count_update(state, snapshot_of(backup), measure_update(state))


def made_up_count(state: AddFilesRequest) -> UpdateCount:
    """What a real count says, without making the update, for tests about what follows from it."""

    documents = (DocumentPages(kind="backup", pages=1), DocumentPages(kind="guide", pages=2))
    return replace(measure_update(state), plan=PagePlan(documents=documents, exact=True))


# The files


def test_chosen_files_and_folders_are_kept_apart(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "receipts", new_files / "tax.pdf")

    assert state.input_paths == [new_files / "tax.pdf"]
    assert state.input_dirs == [new_files / "receipts"]
    assert state.new_files == (new_files / "tax.pdf", new_files / "receipts")


def test_leaving_out_takes_one_away_also_when_it_is_gone(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "receipts", new_files / "tax.pdf")
    (new_files / "tax.pdf").unlink()

    assert state.leave_out([new_files / "tax.pdf"]) is None
    assert state.new_files == (new_files / "receipts",)


def test_a_folder_alone_keeps_its_own_name(backup: OpenBackup, new_files: Path) -> None:
    """Without this the names begin inside the folder, and the core takes it for a deletion."""

    state = task(backup, new_files / "receipts")
    run = update_to_run(state, snapshot_of(backup), new_files / "update")

    assert run.base_dir == new_files
    assert not prepare_review(run)


def test_the_folder_that_the_user_chose_stays(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "receipts")
    state.base_dir = new_files.parent

    run = update_to_run(state, snapshot_of(backup), new_files / "update")

    assert run.base_dir == new_files.parent


def settings_with_base(tmp_path: Path, folder: Path) -> SettingsTaskState:
    """Settings that keep the paths of every update from ``folder``."""

    table = "[defaults.add_files]"
    before, after = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8").split(table)
    after = after.replace('base_dir = ""', f'base_dir = "{folder.as_posix()}"', 1)
    config = tmp_path / "config.toml"
    config.write_text(f"{before}{table}{after}", encoding="utf-8")
    return SettingsTaskState.from_current(config)


@pytest.mark.parametrize("saved_folder", ["around the file", "somewhere else"])
def test_automatic_wins_over_the_folder_in_the_settings(
    backup: OpenBackup, new_files: Path, tmp_path: Path, saved_folder: str
) -> None:
    """The names in the update are for good, so they are what the screen says."""

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    saved = tmp_path if saved_folder == "around the file" else elsewhere
    settings = settings_with_base(tmp_path, saved)
    state = state_from_saved_defaults(AddFilesRequest, {}, settings.values, settings.config_path)
    backup.say_newest_is_last()
    backup.activate("add_files", state)
    state.add_new_files([new_files / "tax.pdf"])
    assert state.base_dir == saved

    state.base_dir = None
    options = {row.key: row for row in update_options(state, backup, settings)}
    assert (options["base_dir"].value, options["base_dir"].changed) == ("automatic", True)
    assert counted(state, backup).plan is not None
    run = update_to_run(state, snapshot_of(backup), tmp_path / "update")
    assert not prepare_review(run)
    assessment = run.assessment
    assert assessment is not None and assessment.assessed is not None
    assert assessment.assessed.prepared.plan.diff.new_paths == ("tax.pdf",)


def test_without_a_choice_the_folder_in_the_settings_is_used(
    new_files: Path, tmp_path: Path
) -> None:
    """`ethernity run add-files` relies on this when --base-dir is left out."""

    settings = settings_with_base(tmp_path, new_files)
    state = AddFilesRequest(config_path=settings.config_path, input_paths=[new_files / "tax.pdf"])

    assert state.resolved_base_dir() == new_files


# The count


def test_the_new_files_are_measured(backup: OpenBackup, new_files: Path) -> None:
    measured = measure_update(task(backup, new_files / "tax.pdf", new_files / "receipts"))

    assert [(row.name, row.size, row.count) for row in measured.rows] == [
        ("tax.pdf", 300, None),
        ("receipts", 120, 2),
    ]
    assert measured.measure is not None
    assert (measured.measure.files, measured.measure.bytes) == (3, 420)


def test_the_counted_pages_are_those_that_the_run_makes(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf")
    state.create_recovery_sheets = True
    snapshot = snapshot_of(backup)

    with patch(
        "ethernity.app.desk.printing.page_plan.plan_document_summary", wraps=plan_document_summary
    ) as layout:
        plan = counted(state, backup).plan
    layout.assert_called_once()
    assert layout.call_args.args[0].doc_type == DOC_TYPE_SHARD
    assert plan is not None
    result = add_files(update_to_run(state, snapshot, new_files / "out" / "update-03"))

    assert plan.exact
    assert result.recovery_check_paths == (result.output_paths[0], *result.output_paths[2:])
    assert [made.kind for made in result.documents] == [made.kind for made in plan.documents]
    assert [made.pages for made in result.documents] == [made.pages for made in plan.documents]
    assert [made.pages for made in result.documents] == [
        len(PdfReader(path).pages) for path in result.output_paths
    ]
    assert [document.kind for document in plan.documents] == ["backup", "guide", *["sheet"] * 3]


def test_a_new_shard_that_does_not_fit_is_reported_without_the_passphrase(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf")
    state.create_recovery_sheets = True
    with patch("ethernity.app.desk.printing.page_plan.fits_qr_payload", return_value=False):
        count = counted(state, backup)

    assert count.problem is not None
    assert count.problem.code == "ADD_FILES_PASSPHRASE_TOO_LONG"
    assert PASSPHRASE not in repr(count)


def test_a_guide_that_does_not_fit_is_not_a_passphrase_problem(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf")
    with patch(
        "ethernity.app.desk.panels.add_facts._plan_update_pages", side_effect=PagesDoNotFit("guide")
    ):
        count = counted(state, backup)

    assert count.problem is not None
    assert count.problem.code == "ADD_FILES_PAGES_NOT_COUNTED"
    assert count.problem.message == "Pages can't be counted"


def test_counting_writes_nothing(backup: OpenBackup, new_files: Path, monkeypatch) -> None:
    empty = new_files / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)

    assert counted(task(backup, new_files / "tax.pdf"), backup).plan is not None
    assert list(empty.iterdir()) == []


def test_pages_are_not_counted_before_the_question_is_answered(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf", answered=False)
    count = counted(state, backup)

    assert count.plan is None
    assert count.problem is None
    assert update_documents(state).pdfs == 2


def test_the_key_of_a_count_follows_what_decides_the_pages(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf")
    before = measure_update(state)
    state.output_dir = new_files / "elsewhere"
    assert before.is_of(state)

    state.qr_chunk_size = 256
    assert not before.is_of(state)
    assert PASSPHRASE not in repr(before)


def test_files_that_are_in_the_backup_already_make_no_update(
    backup: OpenBackup, tmp_path: Path
) -> None:
    name = "notes.txt"
    same = tmp_path / name
    same.write_bytes(FILES[name])
    # The backup has the time of its files too.
    os.utime(same, (1, 1))
    count = counted(task(backup, same), backup)

    assert count.problem is not None
    assert count.problem.message == "Nothing new in these files"


def test_names_that_look_alike_lead_to_the_folder_to_keep_paths_from(
    backup: OpenBackup, tmp_path: Path
) -> None:
    """A file added alone is "will.txt", but the backup has it as "legal/will.txt"."""

    will = tmp_path / "papers" / "legal" / "will.txt"
    will.parent.mkdir(parents=True)
    will.write_bytes(b"To my brother")
    state = task(backup, will)
    count = counted(state, backup)

    assert count.problem is not None
    assert count.problem.message == "Names don't match the backup"
    readiness = update_readiness(state, backup, count, None)
    assert readiness.detail is not None
    assert "Keep paths from" in readiness.detail

    state.base_dir = tmp_path / "papers"
    assert counted(state, backup).plan is not None


def test_the_folder_of_the_original_can_be_added_again(backup: OpenBackup, tmp_path: Path) -> None:
    """Its files keep the names that they have in the backup, so they are not in there twice."""

    papers = tmp_path / "papers"
    newest = snapshot_of(backup).newest
    assert newest is not None
    for path, _size in newest.files:
        (papers / path).parent.mkdir(parents=True, exist_ok=True)
        (papers / path).write_bytes(b"changed")
    state = task(backup, papers)
    assert counted(state, backup).plan is not None
    assert update_to_run(state, snapshot_of(backup), tmp_path / "update").base_dir == papers

    (papers / "notes.txt").unlink()
    count = counted(state, backup)
    assert count.problem is not None
    assert count.problem.message == "An update can't take files out"


# Whether it can go on


def test_it_says_what_is_missing_first(backup: OpenBackup, new_files: Path) -> None:
    state = AddFilesRequest(config_path=DEFAULT_CONFIG_PATH)
    assert update_readiness(state, OpenBackup(), None, None).words == "Open a backup first"

    state = task(backup, answered=False)
    asks = update_readiness(state, backup, None, None)
    assert (asks.words, asks.kind, asks.blocks) == ("Choose files to add", "asks", True)

    state.add_new_files([new_files / "tax.pdf"])
    asks = update_readiness(state, backup, counted(state, backup), None)
    assert (asks.words, asks.kind, asks.blocks) == ("1 question left", "asks", True)


def test_a_counted_update_is_ready(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "tax.pdf")
    counting = update_readiness(state, backup, measure_update(state), None)
    ready = update_readiness(state, backup, made_up_count(state), None)

    assert (counting.words, counting.blocks) == ("2 PDFs, counting pages", False)
    assert (ready.words, ready.kind, ready.blocks) == ("2 PDFs, 3 pages", "ready", False)


def test_a_count_of_other_files_does_not_count(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "tax.pdf")
    count = made_up_count(state)
    state.add_new_files([new_files / "receipts"])

    assert update_readiness(state, backup, count, None).kind == "counting"


def test_a_file_that_is_gone_can_be_left_out(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "tax.pdf", new_files / "receipts")
    (new_files / "tax.pdf").unlink()
    count = counted(state, backup)
    readiness = update_readiness(state, backup, count, None)

    assert (readiness.words, readiness.kind) == ("1 file is gone", "wrong")
    assert readiness.way_out is not None
    assert (readiness.way_out.key, readiness.way_out.label) == ("leave_out", "Leave it out")
    assert count.problem_paths == (new_files / "tax.pdf",)
    assert [row.problem for row in count.rows] == ["missing", None]
    assert [row.reason for row in count.rows] == ["gone", ""]


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs a folder that can be closed"
)
def test_an_unreadable_folder_is_told_and_does_no_harm(backup: OpenBackup, new_files: Path) -> None:
    folder = new_files / "receipts"
    state = task(backup, folder)
    folder.chmod(0)
    try:
        readiness = update_readiness(state, backup, counted(state, backup), None)
    finally:
        folder.chmod(0o755)

    assert (readiness.words, readiness.kind) == ("1 folder can't be opened", "wrong")


# Where it is saved


def test_the_folder_is_named_like_the_core_does_it(backup: OpenBackup, new_files: Path) -> None:
    state, snapshot = task(backup, new_files / "tax.pdf"), snapshot_of(backup)
    folder = update_folder(state, snapshot, new_files)

    assert folder == new_files / f"backup-{snapshot.backup_id}-update-03"
    state.output_dir = new_files / "disk" / "an old name"
    assert update_folder(state, snapshot, new_files) == new_files / "disk" / folder.name


def test_an_update_that_is_there_already_is_told_before_the_question(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf", answered=False)
    folder = update_folder(state, snapshot_of(backup), new_files)
    assert folder is not None
    assert check_update_folder(folder).issue is None
    folder.mkdir()
    check = check_update_folder(folder)
    readiness = update_readiness(state, backup, counted(state, backup), check)

    assert (readiness.words, readiness.kind) == ("Update 03 is already here", "wrong")
    assert readiness.detail == "it won't be replaced"
    # Nothing of a backup is in there, so there is nothing to load.
    assert check.pages == ()
    assert readiness.way_out is not None
    assert readiness.way_out.key == "change_folder"


def test_pages_in_the_folder_that_is_there_can_be_loaded(tmp_path: Path) -> None:
    folder = tmp_path / "backup-x-update-03"
    folder.mkdir()
    asked = []

    check = check_update_folder(folder, look=lambda paths: asked.append(paths) or tuple(paths))

    assert asked == [(folder,)]
    assert check.pages == (folder,)


def test_no_page_is_read_in_the_folder_when_the_backup_can_take_none(tmp_path: Path) -> None:
    folder = tmp_path / "backup-x-update-03"
    folder.mkdir()

    def look(_paths: Sequence[Path]) -> tuple[Path, ...]:
        raise AssertionError("Nobody can load these pages")

    check = check_update_folder(folder, can_load=False, look=look)

    assert check.issue == check_update_folder(folder).issue is not None
    assert check.pages == ()


def test_a_folder_that_cannot_be_written_to_asks_for_another(
    backup: OpenBackup, new_files: Path
) -> None:
    state = task(backup, new_files / "tax.pdf")
    file = new_files / "tax.pdf" / "update"
    readiness = update_readiness(state, backup, made_up_count(state), check_update_folder(file))

    assert (readiness.words, readiness.kind) == ("Can't save here", "wrong")


# Choices


def test_new_sheets_start_with_the_usual_number(backup: OpenBackup) -> None:
    state = task(backup)
    (sheets,) = sheet_choices(state)
    assert (sheets.value, sheets.can_go_down, sheets.changed) == ("none", False, False)

    assert step_update_choice(state, backup, "sheets", 1, SETTINGS) is None
    assert [row.value for row in sheet_choices(state)] == ["3", "2"]
    assert update_documents(state).pdfs == 5


def test_fewer_sheets_lower_how_many_are_needed(backup: OpenBackup) -> None:
    state = task(backup)
    step_update_choice(state, backup, "sheets", 1, SETTINGS)
    for _ in range(2):
        assert step_update_choice(state, backup, "sheets", -1, SETTINGS) is None
    assert (state.recovery_threshold, state.recovery_sheet_count) == (1, 1)
    assert step_update_choice(state, backup, "sheets", -1, SETTINGS) is None
    assert not state.create_recovery_sheets


def options(state: AddFilesRequest, backup: OpenBackup) -> dict[str, str]:
    return {row.label: row.value for row in update_options(state, backup, SETTINGS)}


def test_source_and_signature_choices_appear_together_when_pages_are_loaded() -> None:
    state, backup = AddFilesRequest(), OpenBackup()
    before = update_options(state, backup, SETTINGS)
    assert [row.key for row in before] == ["base_dir", "update_mode", "qr_chunk_size"]

    backup.load(BackupSource("text", text="typed"))
    backup.use_signatures(codes=Path("signatures.txt"))
    source, signatures, *rest = update_options(state, backup, SETTINGS)
    assert (source.key, source.value) == ("source", "typed text")
    assert (signatures.key, signatures.value) == ("signatures", "signatures.txt")
    assert source.changed and signatures.changed
    assert tuple(rest) == before


def test_update_density_keeps_its_hint_and_can_return_to_a_custom_default() -> None:
    state, backup, settings = AddFilesRequest(), OpenBackup(), SettingsTaskState()
    settings.set_setting_value("qr_chunk_size", 700)
    default = update_options(state, backup, settings)[-1]
    assert default.value == "700 bytes"
    assert step_update_choice(state, backup, default.key, -1, settings) is None
    lowered = update_options(state, backup, settings)[-1]
    assert lowered.value == "640 bytes"
    assert lowered.hint == default.hint == "More: fewer pages, finer codes"
    assert step_update_choice(state, backup, default.key, 1, settings) is None
    assert state.qr_chunk_size is None
    assert update_options(state, backup, settings)[-1] == default


def test_the_options(backup: OpenBackup) -> None:
    state = task(backup)

    assert options(state, backup) == {
        "Read from": "exported codes",
        "Signatures from": "the backup",
        "Keep paths from": "automatic",
        "Update holds": "all changes",
        "QR code density": "512 bytes",
    }
    assert step_update_choice(state, backup, "qr_chunk_size", 1, SETTINGS) is None
    assert options(state, backup)["QR code density"] == "640 bytes"
    changed = [row.key for row in update_options(state, backup, SETTINGS) if row.changed]
    assert changed == ["source", "qr_chunk_size"]


def test_what_an_update_holds_is_set_by_the_first_one(backup: OpenBackup, tmp_path: Path) -> None:
    state = task(backup)
    fixed = next(row for row in update_options(state, backup, SETTINGS) if row.key == "update_mode")
    assert (fixed.can_go_down, fixed.can_go_up) == (False, False)
    assert fixed.hint == "Set by the first update"

    write_codes(tmp_path / "codes.txt", small_backup().signed)
    first = opened(tmp_path / "codes.txt")
    state = task(first)
    assert step_update_choice(state, first, "update_mode", 1, SETTINGS) is None
    assert state.update_mode == UpdateMode.INCREMENTAL
    assert options(state, first)["Update holds"] == "only what is new"


def test_the_design_and_the_paper_go_round(backup: OpenBackup) -> None:
    state = task(backup)
    before = print_choices(state, SETTINGS)
    assert before == (SETTINGS.design, SETTINGS.paper_size)

    step_print_choice(state, SETTINGS, "design", 1)
    step_print_choice(state, SETTINGS, "paper_size", 1)
    after = print_choices(state, SETTINGS)
    assert after[0] != before[0]
    assert after[1] != before[1]

    step_print_choice(state, SETTINGS, "paper_size", -1)
    step_print_choice(state, SETTINGS, "design", -1)
    assert print_choices(state, SETTINGS) == before


# What it holds, shows and hands over


def test_the_update_has_its_number_in_the_list(backup: OpenBackup) -> None:
    state = task(backup)
    rows = update_rows(update_documents(state), snapshot_of(backup))

    assert [row.name for row in rows] == ["Update 03", "Recovery guide"]


def test_quitting_names_the_new_files(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "tax.pdf", new_files / "receipts")
    (work,) = held_work({"add_files": state}, SETTINGS)

    assert work.words == "an opened backup, 1 new folder, 1 new file, a typed passphrase"


def test_the_run_gets_a_copy_with_everything_settled(backup: OpenBackup, new_files: Path) -> None:
    state = task(backup, new_files / "tax.pdf")
    folder = new_files / "out"
    run = update_to_run(state, snapshot_of(backup), folder)

    assert run is not state
    assert state.output_dir is None
    assert (run.output_dir, run.new_files) == (folder, state.new_files)
    assert run.recovery_session is state.recovery_session


def test_a_backup_that_is_not_open_has_no_folder_for_an_update(backup: OpenBackup) -> None:
    snapshot = snapshot_of(backup)
    locked = replace(snapshot, phase="locked", versions=())

    assert update_folder(AddFilesRequest(), locked, Path("/")) is None
