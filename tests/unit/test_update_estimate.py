"""The pages of an update are counted from its size alone. They are those of the real documents."""

from __future__ import annotations

import sys
from collections.abc import Callable, Hashable, Iterable
from dataclasses import replace
from pathlib import Path
from random import Random

import pytest

from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.encoding.framing import DOC_ID_LEN
from ethernity.extensions.staging import StagedExtensionPaths
from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.designs import list_design_definitions, supported_paper_size_names
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from ethernity.tasks import update_estimate
from ethernity.tasks.add_files import AddFilesTaskState
from ethernity.tasks.backup_snapshot import BackupSource
from ethernity.tasks.kept_size import KeptSize
from ethernity.tasks.open_backup import OpenBackup, read_backup
from ethernity.tasks.update_estimate import (
    MadeUpdate,
    UpdatePages,
    lay_out_update,
    make_update,
    update_settings,
)
from ethernity.workflows.add_files.errors import AddFilesWorkflowError
from ethernity.workflows.add_files.main_document_rendering import build_main_qr_payloads
from ethernity.workflows.add_files.models import (
    EncryptedExtension,
    ExtensionPublication,
    PreparedAddFilesRun,
)
from ethernity.workflows.add_files.output_settings import resolve_add_files_output_settings
from ethernity.workflows.add_files.prepare import (
    encrypt_prepared_extension_document,
    prepare_add_files_run,
)
from ethernity.workflows.add_files.recovery_rendering import build_recovery_inputs
from ethernity.workflows.add_files.request import AddFilesRequest
from ethernity.workflows.recovery.session import RecoverySession
from ethernity.workflows.shared.source_files import source_files_version
from tests.support.counted_work import CountedWork, Work, count_work, edit_in_place
from tests.unit.small_backups import PASSPHRASE, small_backup, write_codes

Request = tuple[AddFilesRequest, RecoverySession]
Real = tuple[PreparedAddFilesRun, EncryptedExtension]
ALL_DESIGNS = [
    (name, paper)
    for name, definition in list_design_definitions().items()
    for paper in supported_paper_size_names(name, doc_types=definition.documents)
]


def _request(
    folder: Path, new: bytes, *, updates: int = 1, mode: UpdateMode = UpdateMode.CUMULATIVE
) -> Request:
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
    state = AddFilesTaskState(config_path=DEFAULT_CONFIG_PATH, use_saved_base_dir=False)
    backup.fill("add_files", state)
    assert state.add_new_files([file]) is None
    return state.to_add_files_request(), state.recovery_session


@pytest.fixture(scope="module", params=[40, 9_000, 60_000])
def real(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Real:
    """An update that is really made, with this many bytes of new files."""

    contents = Random(1).randbytes(request.param)
    asked, session = _request(tmp_path_factory.mktemp("real"), contents)
    prepared = prepare_add_files_run(asked, session=session)
    return prepared, encrypt_prepared_extension_document(prepared)


def _real_pages(prepared: PreparedAddFilesRun, encrypted: EncryptedExtension) -> UpdatePages:
    """Lay out the documents as the run does, with their real contents and keys."""

    output = resolve_add_files_output_settings(prepared, create_layout_debug_dir=False)
    nowhere = Path("unused.pdf")
    paths = StagedExtensionPaths(nowhere, nowhere, (0, 0), (0, 0), nowhere, nowhere)
    update = ExtensionPublication(prepared=prepared, encrypted=encrypted, paths=paths)
    service = RenderService(output.config)
    origin = DocumentOrigin(
        kind="extension",
        extension_index=prepared.next_index,
        update_mode=encrypted.built.document.header.update_mode,
        root_doc_id=prepared.root_doc_hash[:DOC_ID_LEN].hex(),
    )
    frames, signature, codes, payloads = build_main_qr_payloads(
        update, output_settings=output, render_service=service
    )
    guide = build_recovery_inputs(
        update,
        output_settings=output,
        render_service=service,
        frames=frames,
        auth_frame=signature,
        layout_debug_json_path=lambda _folder, _name: None,
        origin=origin,
    )
    main = service.qr_inputs(codes, nowhere, qr_payloads=payloads, origin=origin)
    return UpdatePages(
        update=plan_document_summary(main).page_count,
        guide=plan_document_summary(guide).page_count,
        codes=len(payloads),
    )


@pytest.mark.parametrize(("design", "paper"), ALL_DESIGNS)
def test_the_pages_are_those_of_the_real_documents(real: Real, design: str, paper: str) -> None:
    prepared, encrypted = real
    for density in (None, 200):
        asked = replace(prepared.request, design=design, paper_size=paper, qr_chunk_size=density)
        made = MadeUpdate(
            encrypted_bytes=len(encrypted.ciphertext),
            index=prepared.next_index,
            root_doc_hash=prepared.root_doc_hash,
            update_mode=prepared.plan.update_mode,
            passphrase=prepared.encryption_passphrase,
        )

        counted = lay_out_update(made, update_settings(asked))

        assert counted == _real_pages(replace(prepared, request=asked), encrypted)


# With a size that was kept


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    return count_work(monkeypatch)


@pytest.fixture
def asked(tmp_path: Path) -> Request:
    folder = tmp_path / ("m" * 90)
    folder.mkdir()
    return _request(folder, Random(2).randbytes(3_000), updates=0)


def test_an_update_that_is_still_the_same_is_made_once(asked: Request, work: CountedWork) -> None:
    kept = KeptSize()
    first = make_update(*asked, kept)
    assert work.take() == Work({"photo.bin": 1}, packs=1, keys=1)

    assert make_update(*asked, kept) == first
    assert work.take() == Work()


def _file(request: AddFilesRequest) -> Path:
    return Path(request.input_paths[0])


def _edited(request: AddFilesRequest) -> AddFilesRequest:
    edit_in_place(_file(request), bytes(3_000))
    return request


def _with_another_file(request: AddFilesRequest) -> AddFilesRequest:
    other = _file(request).with_name("other.bin")
    other.write_bytes(Random(3).randbytes(3_000))
    return replace(request, input_paths=(*request.input_paths, str(other)))


def _with_longer_names(request: AddFilesRequest) -> AddFilesRequest:
    return replace(request, base_directory=str(_file(request).parents[1]))


def _cut_into_smaller_pieces(request: AddFilesRequest) -> AddFilesRequest:
    settings = _file(request).with_name("settings.toml")
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    smaller = text.replace("\ntarget_size = 16384", "\ntarget_size = 4096").replace(
        "\nmax_size = 65536", "\nmax_size = 4096"
    )
    assert smaller != text
    settings.write_text(smaller, encoding="utf-8")
    return replace(request, config_path=settings)


def _in_the_other_mode(request: AddFilesRequest) -> AddFilesRequest:
    return replace(request, update_mode=UpdateMode.INCREMENTAL)


# Windows keeps no time of the last change that a program can't put back.
_NOT_ON_WINDOWS = pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_edited, id="edited", marks=_NOT_ON_WINDOWS),
        pytest.param(_with_another_file, id="other files"),
        pytest.param(_with_longer_names, id="base dir"),
        pytest.param(_in_the_other_mode, id="mode"),
        pytest.param(_cut_into_smaller_pieces, id="settings"),
    ],
)
def test_a_kept_size_is_not_used_for_another_update(
    asked: Request, change: Callable[[AddFilesRequest], AddFilesRequest]
) -> None:
    kept, (request, session) = KeptSize(), asked
    first = make_update(request, session, kept)
    other = change(request)

    assert make_update(other, session, kept) == make_update(other, session) != first


def test_a_kept_size_is_not_used_for_another_backup(asked: Request, tmp_path: Path) -> None:
    """The same files are added to a backup that has more in it."""

    kept, (request, session) = KeptSize(), asked
    first = make_update(request, session, kept)
    (tmp_path / "later").mkdir()
    later, its_session = _request(tmp_path / "later", b"", updates=1)
    # Only the backup is another one.
    later = replace(later, input_paths=request.input_paths, base_directory=request.base_directory)
    assert (later.expected_head_doc_hash, later.allow_stale_head) == (
        request.expected_head_doc_hash,
        request.allow_stale_head,
    )

    found = make_update(later, its_session, kept)

    assert found == make_update(later, its_session)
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
    asked: Request, wrong: dict[str, object]
) -> None:
    kept, (request, session) = KeptSize(), asked
    make_update(request, session, kept)

    with pytest.raises(AddFilesWorkflowError) as found:
        make_update(replace(request, **wrong), session, kept)
    with pytest.raises(AddFilesWorkflowError) as told:
        make_update(replace(request, **wrong), session)
    assert found.value.code == told.value.code


@pytest.mark.parametrize("mode", UpdateMode, ids=str)
def test_what_is_told_of_an_update_is_what_the_run_makes(tmp_path: Path, mode: UpdateMode) -> None:
    """The first count makes the update, and the second one uses the kept size."""

    kept = KeptSize()
    request, session = _request(tmp_path, Random(4).randbytes(3_000), mode=mode)
    request = replace(request, update_mode=None)
    real = prepare_add_files_run(request, session=session)

    for made in (make_update(request, session, kept), make_update(request, session, kept)):
        told = made.index, made.root_doc_hash, made.update_mode, made.passphrase
        assert told == (real.next_index, real.root_doc_hash, mode, real.encryption_passphrase)
    assert real.plan.update_mode == mode


def test_a_file_that_changes_while_the_update_is_made_is_read_again(
    asked: Request, work: CountedWork
) -> None:
    kept, (request, session) = KeptSize(), asked
    file = _file(request)
    # Appended, so that it is noticed on every system.
    work.after_the_next_read(file, lambda: file.write_bytes(bytes(4_000)))
    make_update(request, session, kept)

    assert make_update(request, session, kept) == make_update(request, session)


def test_files_that_were_swapped_for_a_moment_do_not_give_their_size(
    asked: Request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder is moved away after the look at it, and is back for the next count."""

    kept, (request, session) = KeptSize(), asked
    here, away, spare = (tmp_path / name for name in ("here", "away", "spare"))
    for place, size in ((here, 3_000), (away, 9_000)):
        place.mkdir()
        (place / "photo.bin").write_bytes(Random(size).randbytes(size))
    request = replace(request, input_paths=(str(here / "photo.bin"),), base_directory=None)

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
    of_the_others = make_update(request, session, kept)
    swap()

    assert make_update(request, session, kept) == make_update(request, session) != of_the_others


class _NotedSize(KeptSize):
    """Notes what it is asked to keep."""

    def __init__(self) -> None:
        super().__init__()
        self.names: list[Hashable] = []

    def keep(self, name: Hashable, size: int) -> None:
        self.names.append(name)
        super().keep(name, size)


def test_nothing_secret_is_kept_or_shown(asked: Request) -> None:
    kept, (request, session) = _NotedSize(), asked
    made = make_update(request, session, kept)

    assert made.passphrase == PASSPHRASE
    assert len(kept.names) == 1
    assert PASSPHRASE not in repr((made, kept.names))
