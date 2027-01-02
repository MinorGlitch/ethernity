"""The pages of an update are counted from its size alone. They are those of the real documents."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource, OpenBackupSnapshot
from ethernity.app.desk.opening.open_backup import OpenBackup, read_backup
from ethernity.app.desk.panels.add_facts import (
    UpdateCount,
    count_update,
    edit_update_files,
    measure_update,
    update_base,
)
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import age_runtime
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import estimate as update_estimate
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.estimate import (
    lay_out_update,
    make_update,
    update_settings,
)
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.add_files.service import add_files
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.source_files import source_files_version
from ethernity.qr.scan import scan_qr_payloads
from tests.support.backups import FILES, PASSPHRASE, encrypt_quickly, small_backup, write_codes
from tests.support.counting import CountedWork, Work, count_work, edit_in_place

pytestmark = pytest.mark.slow


def _request(
    folder: Path, new: bytes, *, updates: int = 1, mode: UpdateMode = UpdateMode.CUMULATIVE
) -> tuple[AddFilesRequest, OpenBackupSnapshot]:
    """Ask for an update of an opened backup that has this many updates already."""

    codes = folder / "codes.txt"
    write_codes(codes, small_backup(updates=updates, mode=mode).signed)
    backup = OpenBackup()
    backup.load(BackupSource("export", (codes,)))
    backup.use_passphrase(PASSPHRASE)
    reading = backup.reading()
    snapshot = read_backup(reading)
    assert backup.store(reading, snapshot)
    backup.say_newest_is_last()
    file = folder / "photo.bin"
    file.write_bytes(new)
    state = AddFilesRequest(config_path=DEFAULT_CONFIG_PATH, use_saved_base_dir=False)
    backup.activate("add_files", state)
    assert edit_update_files(state, (file,), True) is None
    return state, snapshot


@pytest.mark.parametrize(
    "design,paper,size,density,mode",
    [
        ("archive", "A4", 40, None, UpdateMode.CUMULATIVE),
        ("sentinel", "LETTER", 3000, 200, UpdateMode.INCREMENTAL),
        ("forge", "A5", 9000, None, UpdateMode.CUMULATIVE),
    ],
)
def test_estimate_matches_the_published_update_and_guide(
    tmp_path: Path, design: str, paper: str, size: int, density: int | None, mode: UpdateMode
) -> None:
    request, _ = _request(tmp_path, Random(1).randbytes(size), mode=mode)
    request.output_dir = tmp_path / "published"
    request.design, request.paper_size, request.qr_chunk_size = design, paper, density
    request.update_mode = None
    kept = KeptSize()
    made = make_update(request, kept)
    assert make_update(request, kept) == made
    assert made.passphrase == PASSPHRASE
    assert made.update_mode == mode
    assert made.root_doc_hash == small_backup(updates=1, mode=mode).original.doc_hash
    estimate = lay_out_update(made, update_settings(request))
    assert not request.output_dir.exists()

    result = add_files(request)
    main, guide = result.documents
    assert made.index == result.executed.index == 2
    assert main.pages == estimate.update
    assert guide.pages == estimate.guide
    assert len(scan_qr_payloads([main.path])) == estimate.codes


# With a size that was kept


@pytest.fixture
def work(asked, monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    return count_work(monkeypatch)


@pytest.fixture
def opened(
    tmp_path: Path, monkeypatch, remember_decryption
) -> tuple[AddFilesRequest, OpenBackupSnapshot]:
    # Only the cache tests use the faster encryptor.
    monkeypatch.setattr(age_runtime, "_encrypt_with_pyrage", encrypt_quickly)
    folder = tmp_path / ("m" * 90)
    folder.mkdir()
    return _request(folder, Random(2).randbytes(3_000), updates=0)


@pytest.fixture
def asked(opened: tuple[AddFilesRequest, OpenBackupSnapshot]) -> AddFilesRequest:
    return opened[0]


def _count(
    request: AddFilesRequest, snapshot: OpenBackupSnapshot, kept: KeptSize | None = None
) -> UpdateCount:
    return count_update(request, snapshot, measure_update(request), kept=kept)


def test_an_update_that_is_still_the_same_is_made_once(
    asked: AddFilesRequest, work: CountedWork
) -> None:
    kept = KeptSize()
    with patch.object(kept, "keep", wraps=kept.keep) as save:
        first = make_update(asked, kept)
    save.assert_called_once()
    assert first.passphrase == PASSPHRASE
    assert PASSPHRASE not in repr((first, save.call_args))
    assert work.take() == Work({"photo.bin": 1}, packs=1, keys=1)

    assert make_update(asked, kept) == first
    assert work.take() == Work()


def _edited(request: AddFilesRequest) -> AddFilesRequest:
    edit_in_place(request.input_paths[0], bytes(3_000))
    return request


def _with_another_file(request: AddFilesRequest) -> AddFilesRequest:
    other = request.input_paths[0].with_name("other.bin")
    other.write_bytes(Random(3).randbytes(3_000))
    return request.model_copy(update={"input_paths": [*request.input_paths, other]})


def _with_longer_names(request: AddFilesRequest) -> AddFilesRequest:
    return request.model_copy(update={"base_dir": request.input_paths[0].parents[1]})


def _cut_into_smaller_pieces(request: AddFilesRequest) -> AddFilesRequest:
    settings = request.input_paths[0].with_name("settings.toml")
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    smaller = text.replace("\ntarget_size = 16384", "\ntarget_size = 4096").replace(
        "\nmax_size = 65536", "\nmax_size = 4096"
    )
    assert smaller != text
    settings.write_text(smaller, encoding="utf-8")
    return request.model_copy(update={"config_path": settings})


# Windows keeps no time of the last change that a program can't put back.
_NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_edited, id="edited", marks=_NOT_ON_WINDOWS),
        pytest.param(_with_another_file, id="other files"),
        pytest.param(_with_longer_names, id="base dir"),
        pytest.param(
            lambda original: original.model_copy(update={"update_mode": UpdateMode.INCREMENTAL}),
            id="mode",
        ),
        pytest.param(_cut_into_smaller_pieces, id="settings"),
    ],
)
def test_a_kept_size_is_not_used_for_another_update(
    asked: AddFilesRequest, change: Callable[[AddFilesRequest], AddFilesRequest], work: CountedWork
) -> None:
    kept = KeptSize()
    first = make_update(asked, kept)
    assert work.take() == Work({"photo.bin": 1}, packs=1, keys=1)
    other = change(asked)

    made = make_update(other, kept)
    assert work.take() == Work({path.name: 1 for path in other.input_paths}, packs=1, keys=1)
    assert made == make_update(other) != first


def test_a_kept_size_is_not_used_for_another_backup(asked: AddFilesRequest, tmp_path: Path) -> None:
    """The same files are added to a backup that has more in it."""

    kept = KeptSize()
    first = make_update(asked, kept)
    (tmp_path / "later").mkdir()
    later, _ = _request(tmp_path / "later", b"", updates=1)
    # Only the backup is another one.
    later.input_paths = asked.input_paths
    later.base_dir = asked.base_dir
    assert (later.expected_head_doc_hash, later.allow_stale_head) == (
        asked.expected_head_doc_hash,
        asked.allow_stale_head,
    )

    found = make_update(later, kept)

    assert found == make_update(later)
    assert (found.index, found.encrypted_bytes) != (first.index, first.encrypted_bytes)


@pytest.mark.parametrize(
    "wrong",
    [
        {"passphrase": "another one 4471"},
        {"expected_head_doc_hash": None, "allow_stale_head": False},
    ],
    ids=["passphrase", "no answer"],
)
def test_a_kept_size_does_not_hide_that_the_update_can_not_be_made(
    asked: AddFilesRequest, wrong: dict[str, object]
) -> None:
    kept = KeptSize()
    make_update(asked, kept)

    if "passphrase" in wrong:
        changed = asked.model_copy(update={"inputs": asked.inputs.model_copy(update=wrong)})
    else:
        changed = asked.model_copy(update=wrong)
    with pytest.raises(AddFilesError) as found:
        make_update(changed, kept)
    with pytest.raises(AddFilesError) as told:
        make_update(changed)
    assert found.value.code == told.value.code


def test_changed_files_are_read_again(
    opened: tuple[AddFilesRequest, OpenBackupSnapshot],
    tmp_path: Path,
    work: CountedWork,
) -> None:
    asked, snapshot = opened
    folder = tmp_path / "new"
    folder.mkdir()
    for name in ("a.bin", "b.bin"):
        (folder / name).write_bytes(Random(name).randbytes(12_000))
    asked.input_paths, asked.input_dirs = [], [folder]
    kept = KeptSize()
    first = _count(asked, snapshot, kept)
    assert first.plan is not None
    assert work.take() == Work({"a.bin": 1, "b.bin": 1}, packs=1, keys=1)

    (folder / "b.bin").unlink()
    other = _count(asked, snapshot, kept)
    assert work.take() == Work({"a.bin": 1}, packs=1, keys=1)
    assert other == _count(asked, snapshot)
    assert other.plan is not None
    assert other.plan.documents[0].pages != first.plan.documents[0].pages
    assert not other.is_of(asked.model_copy(update={"paper_size": "LETTER"}))


def test_a_folder_that_becomes_the_original_changes_the_base(
    opened: tuple[AddFilesRequest, OpenBackupSnapshot], tmp_path: Path
) -> None:
    asked, snapshot = opened
    folder = tmp_path / "new"
    folder.mkdir()
    (folder / "new.bin").write_bytes(b"new")
    asked.input_paths, asked.input_dirs = [], [folder]
    kept = KeptSize()
    first = _count(asked, snapshot, kept)
    assert first.plan is not None and update_base(asked, snapshot) == tmp_path

    (folder / "legal").mkdir()
    for name in ("legal/will.txt", "legal/deed.txt"):
        (folder / name).write_bytes(FILES[name])
    asked.design = "ledger"
    other = _count(asked, snapshot, kept)
    assert other.key != first.key
    assert update_base(asked, snapshot) == folder
    assert other == _count(asked, snapshot)
    assert other.plan is None and other.problem is not None
    assert other.problem.code == "DELETE_NOT_SUPPORTED"


@pytest.mark.parametrize("wrong", ["answer", "base dir", "mode"])
def test_a_kept_count_reports_invalid_choices_and_recovers(
    tmp_path: Path, wrong: str, monkeypatch: pytest.MonkeyPatch, remember_decryption
) -> None:
    monkeypatch.setattr(age_runtime, "_encrypt_with_pyrage", encrypt_quickly)
    asked, snapshot = _request(tmp_path, b"another file", mode=UpdateMode.CUMULATIVE)
    kept = KeptSize()
    first = _count(asked, snapshot, kept)
    assert first.plan is not None

    changed = asked.model_copy()
    if wrong == "answer":
        changed.expected_head_doc_hash, changed.allow_stale_head = "ab" * 32, False
        changed.design = "ledger"
    elif wrong == "base dir":
        changed.base_dir = tmp_path / "elsewhere"
        changed.base_dir.mkdir()
    else:
        # The first update has already fixed this series to cumulative.
        changed.update_mode = UpdateMode.INCREMENTAL

    failed = _count(changed, snapshot, kept)
    assert failed.key != first.key
    assert failed.plan is None and failed.problem is not None
    with pytest.raises(AddFilesError) as told:
        make_update(changed)
    assert failed.problem.code == told.value.code
    if wrong == "mode":
        assert failed.problem.code == "CHAIN_INVALID"
    asked.update_mode = UpdateMode.CUMULATIVE
    retry = _count(asked, snapshot, kept)
    assert retry.key != failed.key and retry.plan == first.plan
    assert retry == _count(asked, snapshot)


def test_a_file_that_changes_while_the_update_is_made_is_read_again(
    asked: AddFilesRequest, work: CountedWork
) -> None:
    kept = KeptSize()
    file = asked.input_paths[0]
    # Appended, so that it is noticed on every system.
    work.after_the_next_read(file, lambda: file.write_bytes(bytes(4_000)))
    make_update(asked, kept)

    assert make_update(asked, kept) == make_update(asked)


def test_files_that_were_swapped_for_a_moment_do_not_give_their_size(
    asked: AddFilesRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder is moved away after the look at it, and is back for the next count."""

    kept = KeptSize()
    here, away, spare = (tmp_path / name for name in ("here", "away", "spare"))
    for place, size in ((here, 3_000), (away, 9_000)):
        place.mkdir()
        (place / "photo.bin").write_bytes(Random(size).randbytes(size))
    asked.input_paths = [here / "photo.bin"]
    asked.base_dir = None

    def swap() -> None:
        here.rename(spare)
        away.rename(here)
        spare.rename(away)

    def look_then_swap(paths: Iterable[str | Path | None]) -> str:
        monkeypatch.setattr(update_estimate, "source_files_version", source_files_version)
        version = source_files_version(paths)
        swap()
        return version

    monkeypatch.setattr(update_estimate, "source_files_version", look_then_swap)
    of_the_others = make_update(asked, kept)
    swap()

    assert make_update(asked, kept) == make_update(asked) != of_the_others
