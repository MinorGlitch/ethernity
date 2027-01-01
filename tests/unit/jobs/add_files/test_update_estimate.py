"""The pages of an update are counted from its size alone. They are those of the real documents."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest

from ethernity.app.desk.opening.backup_snapshot import BackupSource
from ethernity.app.desk.opening.open_backup import OpenBackup, read_backup
from ethernity.app.desk.panels.add_facts import edit_update_files
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.crypto import age_runtime
from ethernity.extensions.staging import StagedExtensionPaths
from ethernity.formats.extension_mode import UpdateMode
from ethernity.jobs.add_files import estimate as update_estimate
from ethernity.jobs.add_files.errors import AddFilesError
from ethernity.jobs.add_files.estimate import (
    MadeUpdate,
    UpdatePages,
    lay_out_update,
    make_update,
    update_settings,
)
from ethernity.jobs.add_files.models import (
    EncryptedExtension,
    ExtensionPublication,
    PreparedAddFilesRun,
)
from ethernity.jobs.add_files.output_settings import resolve_add_files_output_settings
from ethernity.jobs.add_files.prepare import (
    encrypt_prepared_extension_document,
    prepare_add_files_run,
)
from ethernity.jobs.add_files.rendering import extension_inputs
from ethernity.jobs.add_files.request import AddFilesRequest
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.jobs.shared.source_files import source_files_version
from ethernity.render.backend_dispatch import plan_document_summary
from tests.support.backups import PASSPHRASE, encrypt_quickly, small_backup, write_codes
from tests.support.counting import CountedWork, Work, count_work, edit_in_place
from tests.support.samples import DESIGNS, PAPER_NAMES

pytestmark = pytest.mark.slow


def _request(
    folder: Path, new: bytes, *, updates: int = 1, mode: UpdateMode = UpdateMode.CUMULATIVE
) -> AddFilesRequest:
    """Ask for an update of an opened backup that has this many updates already."""

    codes = folder / "codes.txt"
    write_codes(codes, small_backup(updates=updates, mode=mode).signed)
    backup = OpenBackup()
    backup.load(BackupSource("export", (codes,)))
    backup.use_passphrase(PASSPHRASE)
    reading = backup.reading()
    assert backup.store(reading, read_backup(reading))
    backup.say_newest_is_last()
    file = folder / "photo.bin"
    file.write_bytes(new)
    state = AddFilesRequest(config_path=DEFAULT_CONFIG_PATH, use_saved_base_dir=False)
    backup.activate("add_files", state)
    assert edit_update_files(state, (file,), True) is None
    return state


def _real_pages(prepared: PreparedAddFilesRun, encrypted: EncryptedExtension) -> UpdatePages:
    """Lay out the documents as the run does, with their real contents and keys."""

    output = resolve_add_files_output_settings(prepared)
    nowhere = Path("unused.pdf")
    paths = StagedExtensionPaths(nowhere, nowhere, (0, 0), (0, 0), nowhere, nowhere)
    update = ExtensionPublication(prepared=prepared, encrypted=encrypted, paths=paths)
    main, guide = extension_inputs(update, output_settings=output)
    assert main.qr_payloads is not None
    return UpdatePages(
        update=plan_document_summary(main).page_count,
        guide=plan_document_summary(guide).page_count,
        codes=len(main.qr_payloads),
    )


@pytest.fixture(scope="module", params=PAPER_NAMES)
def prepared_update(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[PreparedAddFilesRun, EncryptedExtension]:
    # Reuse the same encrypted update across designs. Cover a different file size on each paper.
    paper = request.param
    size = {"A4": 40, "LETTER": 9_000, "A5": 60_000}[paper]
    asked = _request(tmp_path_factory.mktemp("update"), Random(1).randbytes(size))
    asked.paper_size = paper
    prepared = prepare_add_files_run(asked)
    return prepared, encrypt_prepared_extension_document(prepared)


# Reuse identical QR images across designs, but plan every layout with the real payloads.
@pytest.mark.usefixtures("reuse_qr_images")
@pytest.mark.parametrize("design,density", [*((name, None) for name in DESIGNS), ("sentinel", 200)])
def test_the_pages_are_those_of_the_real_documents(
    prepared_update: tuple[PreparedAddFilesRun, EncryptedExtension],
    design: str,
    density: int | None,
) -> None:
    prepared, encrypted = prepared_update
    asked = prepared.request.model_copy(update={"design": design, "qr_chunk_size": density})
    made = MadeUpdate(
        encrypted_bytes=len(encrypted.ciphertext),
        index=prepared.next_index,
        root_doc_hash=prepared.source.chain.root_doc_hash,
        update_mode=prepared.source.update_mode,
        passphrase=prepared.source.passphrase,
    )

    assert lay_out_update(made, update_settings(asked)) == _real_pages(
        replace(prepared, request=asked), encrypted
    )


# With a size that was kept


@pytest.fixture
def work(asked, monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    return count_work(monkeypatch)


@pytest.fixture
def asked(tmp_path: Path, monkeypatch, remember_decryption) -> AddFilesRequest:
    # Cache checks need a real, correctly sized update. The layout comparisons above
    # exercise the production encryptor on all three document sizes.
    monkeypatch.setattr(age_runtime, "_encrypt_with_pyrage", encrypt_quickly)
    folder = tmp_path / ("m" * 90)
    folder.mkdir()
    return _request(folder, Random(2).randbytes(3_000), updates=0)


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
    asked: AddFilesRequest, change: Callable[[AddFilesRequest], AddFilesRequest]
) -> None:
    kept = KeptSize()
    first = make_update(asked, kept)
    other = change(asked)

    assert make_update(other, kept) == make_update(other) != first


def test_a_kept_size_is_not_used_for_another_backup(asked: AddFilesRequest, tmp_path: Path) -> None:
    """The same files are added to a backup that has more in it."""

    kept = KeptSize()
    first = make_update(asked, kept)
    (tmp_path / "later").mkdir()
    later = _request(tmp_path / "later", b"", updates=1)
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
        {"expected_head_doc_hash": "ab" * 32, "allow_stale_head": False},
        {"expected_head_doc_hash": None, "allow_stale_head": False},
    ],
    ids=["passphrase", "answer", "no answer"],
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


@pytest.mark.parametrize("mode", UpdateMode, ids=str)
def test_what_is_told_of_an_update_is_what_the_run_makes(tmp_path: Path, mode: UpdateMode) -> None:
    """The first count makes the update, and the second one uses the kept size."""

    kept = KeptSize()
    request = _request(tmp_path, Random(4).randbytes(3_000), mode=mode)
    request.update_mode = None
    real = prepare_add_files_run(request)

    made = make_update(request, kept)
    assert make_update(request, kept) == made
    assert (made.index, made.root_doc_hash, made.update_mode, made.passphrase) == (
        real.next_index,
        real.source.chain.root_doc_hash,
        mode,
        real.source.passphrase,
    )
    assert real.source.update_mode == mode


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
