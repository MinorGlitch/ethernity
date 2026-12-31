"""Counting the pages of a backup before it is made."""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest
from pypdf import PdfReader

from ethernity.app.desk.printing.backup_estimate import BackupEstimate, lay_out_codes, packed_size
from ethernity.app.desk.printing.page_plan import (
    BackupCount,
    DocumentPages,
    DocumentRow,
    PagePlan,
    PageSamples,
    backup_count_key,
    count_backup,
    document_rows,
    documents_to_make,
)
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.app.desk.readiness import backup_readiness
from ethernity.config._toml_support import load_toml
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import (
    MAX_CIPHERTEXT_BYTES,
    MAX_DECOMPRESSED_PAYLOAD_BYTES,
    MAX_MANIFEST_FILES,
)
from ethernity.core.execution_control import ExecutionControl, OperationCancelled, execution_session
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import create_backup, settled_backup_request
from ethernity.jobs.shared.backup import backup_config
from ethernity.jobs.shared.backup_facts import SheetQuorum
from ethernity.jobs.shared.documents import DocumentKind
from ethernity.jobs.shared.file_scan import files_in, measure_inputs
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.render.designs import list_design_definitions
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from tests.support.commands import locked_folder
from tests.support.samples import DESIGNS

SECRET = "zulu-marmalade-4471"
FILE_KINDS: dict[str, DocumentKind] = {
    "qr_document": "backup",
    "recovery_document": "guide",
    "recovery_kit_index": "inventory",
    "shard": "sheet",
    "signing-key-shard": "signing_sheet",
}


@pytest.fixture
def settings_file(tmp_path: Path) -> Path:
    path = tmp_path / "settings" / "config.toml"
    path.parent.mkdir()
    path.write_bytes(DEFAULT_CONFIG_PATH.read_bytes())
    return path


@pytest.fixture
def state(tmp_path: Path, settings_file: Path) -> BackupRequest:
    note = tmp_path / "records" / "note.bin"
    note.parent.mkdir()
    note.write_bytes(Random(11).randbytes(1500))
    return BackupRequest(
        input_paths=[note], config_path=settings_file, output_dir=tmp_path / "saved"
    )


@pytest.fixture
def locked(tmp_path: Path) -> Iterator[Path]:
    with locked_folder(tmp_path) as folder:
        yield folder


def _planned(count: BackupCount) -> PagePlan:
    assert count.problem is None
    assert count.plan is not None
    return count.plan


def _made(paths: tuple[Path, ...]) -> Counter[tuple[DocumentKind, int]]:
    made: Counter[tuple[DocumentKind, int]] = Counter()
    for path in paths:
        prefix = max((name for name in FILE_KINDS if path.name.startswith(name)), key=len)
        made[FILE_KINDS[prefix], len(PdfReader(path).pages)] += 1
    return made


def _expected(plan: PagePlan) -> Counter[tuple[DocumentKind, int | None]]:
    return Counter((document.kind, document.pages) for document in plan.documents)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.slow
def test_a_real_backup_has_exactly_the_planned_pages(state: BackupRequest, design: str) -> None:
    state.design = design
    state.set_sheet_count(2)
    state.set_signing_key("sharded")
    if design == "sentinel":
        # Enough of them to give its inventory a third page.
        assert state.set_signing_sheet_count(3) is None
    if design == "maritime":
        # Enough codes for several pages of its backup.
        state.input_paths[0].write_bytes(Random(11).randbytes(6000))
        state.qr_chunk_size = 256
    plan = _planned(count_backup(state))
    if design == "sentinel":
        assert _expected(plan)["inventory", 3] == 1
    if design == "maritime":
        assert _expected(plan)["backup", 3] == 1

    result = create_backup(state)

    assert _made(result.output_paths) == _expected(plan)
    assert plan.pdfs == len(result.output_paths)


@pytest.mark.slow
def test_a_real_backup_that_prints_a_long_passphrase_has_the_planned_pages(
    state: BackupRequest,
) -> None:
    state.set_sheet_count(0)
    state.set_own_passphrase((SECRET + " ") * 60)
    plan = _planned(count_backup(state))

    result = create_backup(state)

    assert _made(result.output_paths) == _expected(plan)


def test_the_guide_grows_with_a_passphrase_that_it_prints(state: BackupRequest) -> None:
    state.input_paths[0].write_bytes(Random(11).randbytes(3000))
    state.set_sheet_count(0)

    pages = []
    for own in (None, "k" * 600, "k" * 3000):
        state.set_own_passphrase(own)
        plan = _planned(count_backup(state))
        pages += [document.pages for document in plan.documents if document.kind == "guide"]

    assert pages == [4, 5, 6]


def test_the_guide_does_not_grow_with_a_passphrase_that_lives_in_the_sheets(
    state: BackupRequest,
) -> None:
    made_up = _planned(count_backup(state))
    state.set_own_passphrase("k" * 600)

    assert _planned(count_backup(state)) == made_up


def test_documents_come_in_the_order_they_are_kept(state: BackupRequest) -> None:
    state.set_signing_key("sharded")

    plan = _planned(count_backup(state))

    assert [(document.kind, document.number, document.total) for document in plan.documents] == [
        ("backup", None, None),
        ("guide", None, None),
        ("inventory", None, None),
        ("sheet", 1, 3),
        ("sheet", 2, 3),
        ("sheet", 3, 3),
        ("signing_sheet", 1, 3),
        ("signing_sheet", 2, 3),
        ("signing_sheet", 3, 3),
    ]


def test_the_documents_are_known_before_their_pages(state: BackupRequest) -> None:
    documents = documents_to_make(state)
    plan = _planned(count_backup(state))

    assert [document.kind for document in documents.documents] == [
        document.kind for document in plan.documents
    ]
    assert (documents.pdfs, documents.pages) == (plan.pdfs, None)
    assert plan.pages == sum(document.pages or 0 for document in plan.documents)


def test_one_count_reads_settings_once(state: BackupRequest) -> None:
    state.design = "maritime"
    state.qr_chunk_size = 200

    with patch("ethernity.config.load.load_toml", wraps=load_toml) as read:
        counted = count_backup(state)

    read.assert_called_once_with(state.config_path)
    assert _planned(counted).pages


def test_early_measurement_saves_a_walk_but_does_not_replace_file_checks(
    state: BackupRequest,
) -> None:
    kept = KeptSize()
    with patch("ethernity.jobs.shared.file_scan.files_in", wraps=files_in) as walk:
        measured = measure_inputs(state.marked)
        first = count_backup(state, measured=measured, kept=kept)
    walk.assert_called_once_with(state.marked)
    assert first.measure == measured
    assert _planned(first) == _planned(count_backup(state))

    measured = measure_inputs(state.marked)
    state.input_paths[0].unlink()
    changed = count_backup(state, measured=measured, kept=kept)
    assert changed.plan is None
    assert changed.problem is not None


def test_the_last_page_of_a_planned_backup_has_the_codes_that_are_left(
    state: BackupRequest,
) -> None:
    state.input_paths[0].write_bytes(Random(11).randbytes(9000))
    # The first page of this design has room for fewer codes than the next ones.
    design = "sentinel"
    state.design = design
    count = count_backup(state)
    backup = _planned(count).documents[0]
    request = state.estimate_request()
    assert request is not None
    config, plan = settled_backup_request(request)
    size = packed_size(request, config, plan)
    estimate = lay_out_codes(size, config, DocumentOrigin(kind="root_backup"))
    assert backup.pages is not None

    document = PrintedDocument("backup", codes=backup.codes)
    codes = [
        len(page_sketch(design, "A4", document, number, backup.pages).codes)
        for number in range(1, backup.pages + 1)
    ]

    assert backup.codes == sum(codes) == estimate.qr_count
    assert 0 < codes[-1] < codes[-2]


def test_the_codes_of_a_backup_are_not_known_before_it_is_counted(state: BackupRequest) -> None:
    assert documents_to_make(state).documents[0].codes is None


def test_the_pile_has_one_row_for_all_sheets_of_a_kind() -> None:
    sheets = [
        DocumentPages(kind=kind, pages=2, number=number, total=3)
        for kind in ("sheet", "signing_sheet")
        for number in (1, 2, 3)
    ]
    plan = PagePlan(
        documents=(
            DocumentPages(kind="backup", pages=14),
            DocumentPages(kind="guide", pages=54),
            DocumentPages(kind="inventory", pages=2),
            *sheets,
        ),
        exact=False,
    )

    rows = document_rows(plan)

    assert rows == (
        DocumentRow(kind="backup", name="Backup", pages=14),
        DocumentRow(kind="guide", name="Recovery guide", pages=54),
        DocumentRow(kind="inventory", name="Inventory", pages=2),
        DocumentRow(kind="sheet", name="Shards", pages=6),
        DocumentRow(kind="signing_sheet", name="Signing-key shards", pages=6),
    )


def test_a_document_that_is_not_made_has_no_row(state: BackupRequest) -> None:
    state.set_sheet_count(0)
    state.design = next(
        name
        for name, design in list_design_definitions().items()
        if "kit_index" not in design.documents
    )

    rows = document_rows(_planned(count_backup(state)))

    assert [row.name for row in rows] == ["Backup", "Recovery guide"]


@pytest.mark.parametrize("counting", [True, False])
def test_rows_without_pages_say_whether_these_are_being_counted(
    state: BackupRequest, counting: bool
) -> None:
    rows = document_rows(documents_to_make(state), counting=counting)

    assert [row.name for row in rows] == [
        "Backup",
        "Recovery guide",
        "Inventory",
        "Shards",
    ]
    assert {(row.pages, row.counting) for row in rows} == {(None, counting)}


def test_a_row_with_pages_is_not_being_counted() -> None:
    plan = PagePlan(
        documents=(DocumentPages(kind="backup", pages=3), DocumentPages(kind="guide", pages=None)),
        exact=False,
    )

    rows = document_rows(plan, counting=True)

    assert [(row.pages, row.counting) for row in rows] == [(3, False), (None, True)]


def test_many_sheets_are_planned_without_making_them(
    monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Counting pages must not split a passphrase")

    monkeypatch.setattr("ethernity.crypto.sharding.Shamir.split", forbidden)

    plan = PageSamples(
        backup_config(settings_file, "A4", "sentinel", None), recovery=SheetQuorum(200, 255)
    ).backup(BackupEstimate(1, 2, encrypted_bytes=600))

    assert plan.pdfs == 258
    assert not plan.exact


def test_nothing_marked_counts_nothing(settings_file: Path) -> None:
    count = count_backup(BackupRequest(config_path=settings_file))

    assert (count.packed_bytes, count.plan, count.problem) == (None, None, None)


def test_too_much_for_paper_says_how_much(state: BackupRequest) -> None:
    fits = count_backup(state)
    request = state.estimate_request()
    assert request is not None
    size = packed_size(request, *settled_backup_request(request))
    state.input_paths[0].write_bytes(Random(7).randbytes(MAX_CIPHERTEXT_BYTES + 1_800_000))

    count = count_backup(state)

    assert count.problem is not None
    assert count.problem.code == "BACKUP_TOO_LARGE"
    assert count.problem.message == "1.8 MB too much. One backup holds 1.0 MB after packing."
    assert count.over_by is not None
    assert 1_800_000 < count.over_by < 1_802_000
    assert count.packed_bytes == MAX_CIPHERTEXT_BYTES + count.over_by
    assert count.measure is not None
    assert count.measure.files == 1
    assert fits.over_by is None
    assert fits.packed_bytes == size
    assert fits.limit_bytes == count.limit_bytes == MAX_CIPHERTEXT_BYTES


def test_more_than_64_mib_names_that_limit(state: BackupRequest) -> None:
    os.truncate(state.input_paths[0], MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_TOO_MANY_BYTES"
    assert "67.1 MB" in problem.message


def test_more_than_2048_files_names_that_limit(state: BackupRequest) -> None:
    folder = state.input_paths[0].parent
    for number in range(MAX_MANIFEST_FILES):
        (folder / f"{number}.txt").touch()
    state.mark(folder)

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_TOO_MANY_FILES"
    assert "2,048 files" in problem.message


def test_files_that_are_gone_are_counted_and_can_be_left_out(state: BackupRequest) -> None:
    folder = state.input_paths[0].parent
    gone = (folder / "trust.pdf", folder / "will.pdf")
    for path in gone:
        path.touch()
        state.mark(path)
        path.unlink()

    count = count_backup(state)

    assert count.problem is not None
    assert (count.problem.code, count.problem.message) == ("BACKUP_FILES_GONE", "2 files are gone")
    assert count.problem_paths == gone
    for path in count.problem_paths:
        assert state.unmark(path) is None
    assert count_backup(state).problem is None


def test_a_folder_that_is_gone_is_called_a_folder(state: BackupRequest, tmp_path: Path) -> None:
    folder = tmp_path / "legal"
    folder.mkdir()
    state.mark(folder)
    folder.rmdir()

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.message == "1 folder is gone"


def test_an_empty_folder_and_a_link_say_what_is_wrong(state: BackupRequest, tmp_path: Path) -> None:
    folder = tmp_path / "legal"
    folder.mkdir()
    state.unmark(state.input_paths[0])
    state.mark(folder)
    empty = count_backup(state).problem
    try:
        (folder / "copy").symlink_to(tmp_path)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"links are unavailable: {exc}")
    link = count_backup(state).problem

    assert empty is not None
    assert empty.message == "There are no files in what you marked"
    assert link is not None
    assert link.message == "1 link can't be backed up"


def test_files_outside_the_folder_to_keep_paths_from_are_refused(
    state: BackupRequest, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    state.set_base_dir(other)
    outside = count_backup(state).problem
    state.set_base_dir(tmp_path)

    assert outside is not None
    assert outside.code == "BACKUP_OUTSIDE_BASE_DIR"
    assert count_backup(state).problem is None


def test_a_locked_folder_to_keep_paths_from_is_named(state: BackupRequest, locked: Path) -> None:
    state.set_base_dir(locked / "inside")

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_BASE_DIR_LOCKED"
    assert problem.message == "The folder to keep paths from can't be opened"


def test_a_folder_to_keep_paths_from_that_is_gone_is_named(
    state: BackupRequest, tmp_path: Path
) -> None:
    state.set_base_dir(tmp_path / "nowhere")

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_BASE_DIR_GONE"


def test_a_link_as_the_folder_to_keep_paths_from_is_named(
    state: BackupRequest, tmp_path: Path
) -> None:
    link = tmp_path / "shortcut"
    try:
        link.symlink_to(state.input_paths[0].parent)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"links are unavailable: {exc}")
    state.set_base_dir(link)

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_BASE_DIR_LINKED"
    assert problem.message == "The folder to keep paths from is a link. Choose the real folder."


def test_a_path_that_no_disk_can_have_is_named(state: BackupRequest, tmp_path: Path) -> None:
    state.set_base_dir(tmp_path / "bad\0name")
    base = count_backup(state).problem
    state.set_base_dir(None)
    state.mark(tmp_path / "bad\0name")
    marked = count_backup(state)

    assert base is not None
    assert base.code == "BACKUP_BASE_DIR_LOCKED"
    assert marked.problem is not None
    assert marked.problem.code == "BACKUP_FILES_LOCKED"
    assert marked.problem_paths == (tmp_path / "bad\0name",)


def test_a_passphrase_that_can_not_be_written_down_is_not_blamed_on_the_settings(
    state: BackupRequest,
) -> None:
    # A run or an old screen can set the field itself, past the check in the setter.
    state.passphrase = f"{SECRET}\udcff"

    count = count_backup(state)

    assert count.problem is not None
    assert count.problem.code == "BACKUP_PASSPHRASE_UNUSABLE"
    assert count.problem.section == "recovery"
    assert SECRET not in repr(count)
    ready = backup_readiness(state, count, None)
    assert (ready.words, ready.blocks) == ("Passphrase can't be used", True)


def test_a_fault_while_counting_is_not_blamed_on_the_settings(
    state: BackupRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError(SECRET)

    monkeypatch.setattr(RenderService, "recovery_inputs", broken)

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_PAGES_NOT_COUNTED"
    assert SECRET not in repr(problem)


def test_a_passphrase_that_no_sheet_can_hold_is_refused_before_the_run(
    state: BackupRequest,
) -> None:
    state.set_own_passphrase(SECRET * 150)

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "BACKUP_PASSPHRASE_TOO_LONG"
    assert SECRET not in repr(problem)


def test_a_broken_settings_file_is_named_not_the_files(state: BackupRequest) -> None:
    assert state.config_path is not None
    state.config_path.write_text("[page\nsize = ")

    problem = count_backup(state).problem

    assert problem is not None
    assert problem.code == "SETTINGS_FILE_UNUSABLE"


def test_the_key_tells_an_old_count_from_a_current_one(state: BackupRequest) -> None:
    key = count_backup(state).key
    state.output_dir = Path("elsewhere")
    assert backup_count_key(state) == key

    keys = {key}
    state.design = "forge"
    keys.add(backup_count_key(state))
    state.paper_size = "LETTER"
    keys.add(backup_count_key(state))
    for change in (
        lambda: state.set_sheet_count(5),
        lambda: state.set_sheet_count(0),
        lambda: state.set_passphrase_words(12),
        lambda: state.set_own_passphrase("one"),
        lambda: state.set_own_passphrase("two"),
        lambda: state.set_density(640),
        lambda: state.set_base_dir(Path("/")),
        lambda: state.unmark(state.input_paths[0]),
    ):
        assert change() is None
        keys.add(backup_count_key(state))

    assert len(keys) == 11


def test_sheets_can_hold_a_passphrase_that_can_not_be_printed(state: BackupRequest) -> None:
    assert state.set_own_passphrase("two\nlines") is None

    assert _planned(count_backup(state)).pages


def test_nothing_that_is_counted_holds_the_passphrase(state: BackupRequest) -> None:
    state.set_sheet_count(0)
    state.set_own_passphrase(SECRET)
    samples = PageSamples(
        backup_config(DEFAULT_CONFIG_PATH, "A4", "sentinel", None),
        recovery=None,
        own_passphrase=SECRET,
    )

    count = count_backup(state)

    for thing in (state, samples, count, count.plan, count.measure, documents_to_make(state)):
        assert SECRET not in repr(thing)
        assert SECRET not in str(thing)
    assert SECRET not in repr(state.comparable_values())
    assert SECRET not in count.key
    assert count.key not in repr(count)


def test_counting_stops_when_asked(state: BackupRequest) -> None:
    control = ExecutionControl()
    control.request_cancel()

    with execution_session(control), pytest.raises(OperationCancelled):
        count_backup(state)


def test_an_unknown_number_of_pages_is_never_zero() -> None:
    plan = PagePlan(
        documents=(DocumentPages(kind="backup", pages=3), DocumentPages(kind="guide", pages=None)),
        exact=False,
    )

    assert (plan.pdfs, plan.pages) == (2, None)


def test_a_row_of_the_pile_can_stand_for_several_pdfs() -> None:
    sheets = DocumentRow(kind="sheet", name="Shards", pages=3)
    waiting = DocumentRow(kind="sheet", name="Shards", pages=None, counting=True)

    assert (sheets.pages, sheets.counting) == (3, False)
    assert waiting != sheets
    assert len({sheets, waiting, DocumentRow(kind="sheet", name="Shards", pages=3)}) == 2
