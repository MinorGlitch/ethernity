"""What Replace sheets shows about an opened backup, and what it makes of it."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from ethernity.app.desk.held_work import held_work
from ethernity.app.desk.opening.open_backup import (
    BackupSource,
    OpenBackup,
)
from ethernity.app.desk.panels.replace_facts import (
    CountedSheets,
    NewSheets,
    SheetSet,
    about_the_old_sheets,
    check_new_sheets_folder,
    count_new_sheets,
    new_sheets,
    new_sheets_folder,
    replace_choices,
    replace_readiness,
    replace_to_run,
    step_replace_choice,
)
from ethernity.app.desk.preferences import SettingsTaskState
from ethernity.app.desk.printing.choices import step_print_choice
from ethernity.app.desk.task_types import ReplaceEdits, TaskModels
from ethernity.app.desk.widgets.choices import ChoiceRow
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.jobs.replace.request import ReplacementRecoveryRequest
from ethernity.jobs.replace.service import ReplacementResult, replace_recovery_docs
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.issues import JobIssue
from ethernity.jobs.shared.recovery.inputs import RecoveryInputs
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.doc_types import DOC_TYPE_SIGNING_KEY_SHARD
from tests.support.backups import PASSPHRASE, SmallBackup, small_backup, write_codes, write_scans
from tests.support.counting import CountedScans
from tests.unit.app.opening.backups import load, read, snapshot_of

THREE = NewSheets(SheetSet.new(2, 3))


def replacing(backup: OpenBackup) -> ReplacementRecoveryRequest:
    state = ReplacementRecoveryRequest(config_path=DEFAULT_CONFIG_PATH)
    backup.activate("replace_recovery_docs", state)
    return state


def pages_of(small: SmallBackup, folder: Path) -> BackupSource:
    return BackupSource("folder", (write_scans(folder / "pages", page=small.signed),))


@pytest.fixture(scope="module")
def by_passphrase(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    source = pages_of(small_backup(), tmp_path_factory.mktemp("typed"))
    return load(source, PASSPHRASE)


@pytest.fixture(scope="module")
def by_two_sheets(tmp_path_factory: pytest.TempPathFactory) -> OpenBackup:
    """Opened with sheets 1 and 3 of a set of 4, of which 2 are needed."""

    folder, small = tmp_path_factory.mktemp("sheets"), small_backup()
    sheets = small.sheets(total=4)
    old = write_scans(folder / "old", sheet=(sheets[0], sheets[2]))
    return load(pages_of(small, folder), None, old / "sheet-1.png", old / "sheet-2.png")


def rows(state: ReplacementRecoveryRequest, backup: OpenBackup) -> dict[str, ChoiceRow]:
    choices = replace_choices(state, backup, ReplaceEdits())
    return {row.key: row for row in (*choices.rows, *choices.options)}


def values(state: ReplacementRecoveryRequest, backup: OpenBackup) -> list[str]:
    return [row.value for row in replace_choices(state, backup, ReplaceEdits()).rows]


def step(
    state: ReplacementRecoveryRequest,
    backup: OpenBackup,
    key: str,
    *steps: int,
    edits: ReplaceEdits | None = None,
) -> None:
    edits = edits or ReplaceEdits()
    for one in steps:
        assert step_replace_choice(state, backup, edits, key, one) is None


def made(result: ReplacementResult) -> list[tuple[str, int | None]]:
    return [(document.kind, document.pages) for document in result.documents]


def restores(sheets: tuple[Path, ...], backup: OpenBackup) -> bool:
    assert backup.source is not None
    return load(backup.source, None, *sheets).phase == "open"


def test_a_new_set_of_3_sheets_with_2_needed_is_what_it_starts_with(
    by_passphrase: OpenBackup,
) -> None:
    state = replacing(by_passphrase)
    assert values(state, by_passphrase) == ["a new set", "3", "2", "no shards"]
    assert new_sheets(state, by_passphrase.snapshot) == THREE


def test_fewer_sheets_than_needed_lower_that_number_until_there_are_enough_again(
    by_passphrase: OpenBackup,
) -> None:
    state = replacing(by_passphrase)
    edits = ReplaceEdits()
    step(state, by_passphrase, "sheets", -1, -1, edits=edits)
    assert values(state, by_passphrase)[1:3] == ["1", "1"]
    assert not rows(state, by_passphrase)["sheets"].can_go_down
    step(state, by_passphrase, "sheets", 1, 1, 1, edits=edits)
    assert values(state, by_passphrase)[1:3] == ["4", "2"]
    step(state, by_passphrase, "needed", 1, 1)
    assert not rows(state, by_passphrase)["needed"].can_go_up


def test_replacement_threshold_belongs_only_to_unfinished_desk_work() -> None:
    tasks = TaskModels.fresh(SettingsTaskState())
    request = tasks.replace_recovery_docs
    tasks.replace_edits.set_sheet_count(request, 5)
    tasks.replace_edits.set_needed(request, 4)
    tasks.replace_edits.set_sheet_count(request, 1)
    assert request.recovery_threshold == 1
    assert request == ReplacementRecoveryRequest.model_validate(request.model_dump())

    tasks.apply_defaults(SettingsTaskState())
    tasks.replace_edits.set_sheet_count(tasks.replace_recovery_docs, 5)
    assert tasks.replace_recovery_docs.recovery_threshold == 4

    tasks.replace_edits.set_sheet_count(tasks.replace_recovery_docs, 1)
    tasks.reset("replace_recovery_docs")
    tasks.replace_edits.set_sheet_count(tasks.replace_recovery_docs, 5)
    assert tasks.replace_recovery_docs.recovery_threshold == 2


def test_without_the_old_sheets_none_of_them_can_be_printed_again(
    by_passphrase: OpenBackup,
) -> None:
    state = replacing(by_passphrase)
    row = rows(state, by_passphrase)["print"]
    assert (row.kind, row.hint) == ("pick", "To print an old shard again, load the others")
    assert step_replace_choice(state, by_passphrase, ReplaceEdits(), "print", 1) is not None


@pytest.mark.slow
def test_a_missing_sheet_is_printed_again_and_works_with_the_old_ones(
    by_two_sheets: OpenBackup, tmp_path: Path
) -> None:
    state = replacing(by_two_sheets)
    step(state, by_two_sheets, "print", 1)
    assert values(state, by_two_sheets) == ["only shard 2", "4", "2", "no shards"]
    sheets = rows(state, by_two_sheets)
    assert not (sheets["sheets"].can_go_up or sheets["needed"].can_go_up)
    assert new_sheets(state, by_two_sheets.snapshot).recovery == SheetSet(
        SheetQuorum(2, 4), (2,), again=True
    )

    result = replace_recovery_docs(replace_to_run(state, snapshot_of(by_two_sheets), tmp_path))

    assert made(result) == [("sheet", 1)]
    old = by_two_sheets.sheet_files[0]
    assert restores((result.documents[0].path, old), by_two_sheets)


@pytest.mark.slow
def test_a_new_set_opens_the_backup_and_so_do_the_old_sheets(
    by_two_sheets: OpenBackup, tmp_path: Path
) -> None:
    state = replacing(by_two_sheets)

    result = replace_recovery_docs(replace_to_run(state, snapshot_of(by_two_sheets), tmp_path))

    assert made(result) == [("sheet", 1)] * 3
    assert tuple(document.path for document in result.documents) == result.output_paths
    assert {document.path.parent for document in result.documents} == {
        tmp_path / "replacement-recovery-docs"
    }
    assert restores(tuple(document.path for document in result.documents[:2]), by_two_sheets)
    assert restores(by_two_sheets.sheet_files, by_two_sheets)


def test_the_count_stands_for_what_is_missing_and_a_new_set_when_the_sheets_are_gone(
    by_two_sheets: OpenBackup, by_passphrase: OpenBackup
) -> None:
    state = replacing(by_two_sheets)
    state.passphrase_replacement_count = 9
    again = new_sheets(state, by_two_sheets.snapshot).recovery
    assert again is not None
    assert again.numbers == (2, 4)
    by_passphrase.activate("replace_recovery_docs", state)
    assert new_sheets(state, by_passphrase.snapshot) == THREE


def test_the_signing_key_gets_as_many_sheets_or_its_own_number(by_passphrase: OpenBackup) -> None:
    state = replacing(by_passphrase)
    assert "signing_sheets" not in rows(state, by_passphrase)
    step(state, by_passphrase, "signing_key", 1)
    step(state, by_passphrase, "sheets", 1)
    assert new_sheets(state, by_passphrase.snapshot).signing == SheetSet.new(2, 4)
    step(state, by_passphrase, "signing_sheets", 1)
    step(state, by_passphrase, "signing_needed", 1)
    assert new_sheets(state, by_passphrase.snapshot).signing == SheetSet.new(3, 5)
    assert new_sheets(state, by_passphrase.snapshot).recovery == SheetSet.new(2, 4)
    step(state, by_passphrase, "signing_key", -1)
    assert new_sheets(state, by_passphrase.snapshot).signing is None


@pytest.mark.slow
def test_replacing_both_kinds_of_sheet_reuses_the_sealed_backups_scans(
    tmp_path: Path, scans: CountedScans
) -> None:
    sealed = small_backup(sealed=True)
    pages = write_scans(tmp_path / "pages", page=sealed.signed)
    old = write_scans(tmp_path / "old", key=sealed.signing_sheets(total=3)[:2])
    source = BackupSource("files", tuple(sorted(pages.iterdir())))
    backup = load(source, PASSPHRASE)
    keys = sorted(old.iterdir())
    backup.load_sheets(keys, signing_key=True)
    snapshot = read(backup)
    assert backup.phase == "open"
    state = replacing(backup)
    assert set(state.inputs.source_paths) == set(source.paths)
    assert set(state.signing_key_recovery_documents) == set(keys)
    expected = [*source.paths, *keys]
    assert scans.files == expected

    recovery = replace_recovery_docs(replace_to_run(state, snapshot, tmp_path / "recovery"))
    assert made(recovery) == [("sheet", 1)] * 3
    assert scans.files == expected

    assert rows(state, backup)["signing_sheets_from"].value == "its old shards"
    step(state, backup, "signing_key", 1, 1)
    step(state, backup, "print", -1)
    assert values(state, backup) == ["none", "none", "none", "only shard 3"]

    with patch(
        "ethernity.app.desk.printing.page_plan.plan_document_summary", wraps=plan_document_summary
    ) as layout:
        counted = count_new_sheets(state, new_sheets(state, backup.snapshot))
    layout.assert_called_once()
    assert layout.call_args.args[0].doc_type == DOC_TYPE_SIGNING_KEY_SHARD
    assert counted.problem is None
    assert counted.plan.pages == 1
    result = replace_recovery_docs(replace_to_run(state, snapshot_of(backup), tmp_path))

    assert made(result) == [("signing_sheet", 1)]
    assert scans.files == expected
    # Without sheets for the signing key there would be nothing left to print.
    step(state, backup, "signing_key", -1, -1)
    assert values(state, backup) == ["a new set", "3", "2", "no shards"]


def test_text_in_place_of_pages_is_named_among_the_options(tmp_path: Path) -> None:
    path = write_codes(tmp_path / "codes.txt", small_backup().signed)
    backup = OpenBackup()
    backup.load(BackupSource("export", (path,)))
    row = rows(replacing(backup), backup)["source"]
    assert (row.value, row.changed) == ("exported codes", True)


def test_a_folder_that_exists_is_never_taken(by_passphrase: OpenBackup, tmp_path: Path) -> None:
    state = replacing(by_passphrase)
    folder = new_sheets_folder(state, tmp_path)
    assert folder == tmp_path / "replacement-recovery-docs"
    assert check_new_sheets_folder(folder) is None
    folder.mkdir()
    readiness = replace_readiness(
        THREE, CountedSheets(THREE.plan(1)), check_new_sheets_folder(folder), asks_newest=False
    )
    assert (readiness.words, readiness.detail) == ("Already here", "it won't be replaced")
    assert readiness.blocks
    assert readiness.way_out is not None
    assert readiness.way_out.label == "Change folder"
    state.output_dir = tmp_path / "other"
    assert new_sheets_folder(state, tmp_path) == tmp_path / "other"


def test_it_waits_for_the_answer_about_the_newest_update() -> None:
    readiness = replace_readiness(THREE, None, None, asks_newest=True)
    assert (readiness.words, readiness.kind, readiness.blocks) == ("1 question left", "asks", True)


def test_it_says_how_many_pdfs_and_pages_there_will_be(by_passphrase: OpenBackup) -> None:
    before = replace_readiness(THREE, None, None, asks_newest=False)
    assert (before.words, before.kind) == ("3 PDFs, counting pages", "counting")
    counted = count_new_sheets(replacing(by_passphrase), THREE)
    after = replace_readiness(THREE, counted, None, asks_newest=False)
    assert (after.words, after.kind) == ("3 PDFs, 3 pages", "ready")


def test_sheets_that_can_not_be_laid_out_block_with_a_reason() -> None:
    problem = JobIssue(code="X", message="Doesn't fit this design")
    readiness = replace_readiness(
        THREE, CountedSheets(THREE.plan(), problem), None, asks_newest=False
    )
    assert (readiness.words, readiness.blocks) == ("Doesn't fit this design", True)


def test_a_passphrase_that_does_not_fit_is_told_without_it() -> None:
    state = ReplacementRecoveryRequest(
        inputs=RecoveryInputs(passphrase="kiwi " * 900), config_path=DEFAULT_CONFIG_PATH
    )
    counted = count_new_sheets(state, THREE)
    assert counted.problem is not None
    assert counted.problem.code == "REPLACE_RECOVERY_SHEETS_DO_NOT_FIT"
    assert "kiwi" not in repr(counted)


def test_unreadable_sheet_settings_can_be_tried_again(tmp_path: Path) -> None:
    state = ReplacementRecoveryRequest(config_path=tmp_path / "missing.toml")
    counted = count_new_sheets(state, THREE)
    assert counted.problem is not None
    assert counted.problem.code == "REPLACE_RECOVERY_SHEETS_NOT_COUNTED"
    assert counted.can_be_tried_again


def test_design_and_paper_change_together_with_what_they_can_print() -> None:
    state = ReplacementRecoveryRequest()
    settings = SettingsTaskState(options={"render_styles": ("ledger", "sentinel", "archive")})
    step_print_choice(state, settings, "design", 1)
    assert state.design == "archive"
    step_print_choice(state, settings, "paper_size", 1)
    assert state.paper_size != ReplacementRecoveryRequest().paper_size


def test_only_what_the_user_chose_is_held(by_passphrase: OpenBackup) -> None:
    state, defaults = ReplacementRecoveryRequest(), SettingsTaskState()
    assert held_work({"replace_recovery_docs": state}, defaults) == ()
    step(state, by_passphrase, "sheets", 1)
    (held,) = held_work({"replace_recovery_docs": state}, defaults)
    assert held.things == ("changed choices",)


@pytest.mark.parametrize(
    ("sheets", "words"),
    [
        (THREE, "Enough of the old shards still open it. Old and new shards don't mix."),
        (NewSheets(SheetSet(SheetQuorum(2, 3), (3,), True)), "It works with the shards you have"),
        (NewSheets(None, SheetSet.new(1, 2)), "The shards stay as they are."),
    ],
)
def test_it_says_what_becomes_of_the_old_sheets(sheets: NewSheets, words: str) -> None:
    assert about_the_old_sheets(sheets).startswith(words)
