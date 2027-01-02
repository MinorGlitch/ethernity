from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest

from ethernity.app.desk.backup_edits import edit_files
from ethernity.app.desk.printing.backup_estimate import (
    BackupEstimate,
    lay_out_codes,
    packed_size,
)
from ethernity.app.desk.printing.page_plan import backup_count_key, count_backup
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES, MAX_DECOMPRESSED_PAYLOAD_BYTES
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import settled_backup_request
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from tests.support.counting import CountedWork, Work, count_work, edit_in_place


def _estimate(request: BackupRequest) -> BackupEstimate:
    config, plan = settled_backup_request(request)
    size = packed_size(request, config, plan)
    return lay_out_codes(size, config, DocumentOrigin(kind="root_backup"))


def test_backup_estimate_counts_nested_files_and_uses_compression_without_encryption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested = tmp_path / "records" / "year"
    nested.mkdir(parents=True)
    (nested / "a.txt").write_bytes(b"a" * 5000)
    (nested / "b.txt").write_bytes(b"b" * 4000)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Page counts need no encryption, secrets, QR payloads or PDFs")

    monkeypatch.setattr(RenderService, "build_qr_payloads", forbidden)
    monkeypatch.setattr("ethernity.crypto.age_runtime._encrypt_with_pyrage", forbidden)
    monkeypatch.setattr("ethernity.crypto.signing.generate_signing_keypair", forbidden)
    monkeypatch.setattr("ethernity.render.direct_pdf.surface.FpdfSurface.output", forbidden)
    state = BackupRequest(input_dirs=[tmp_path / "records"])
    request = state.estimate_request()
    assert request is not None

    estimate = _estimate(request)

    assert estimate.backup_pages == 1
    assert estimate.qr_count == 2
    assert estimate.encrypted_bytes is not None and 0 < estimate.encrypted_bytes < 9000
    assert sorted(path.name for path in nested.iterdir()) == ["a.txt", "b.txt"]


def test_an_oversized_backup_never_reaches_qr_layout(tmp_path: Path, work: CountedWork) -> None:
    path = tmp_path / "photo.raw"
    path.touch()
    request = BackupRequest(input_paths=[path])
    kept = KeptSize()
    first = count_backup(request, kept=kept)
    assert first.plan is not None
    work.take()
    path.write_bytes(Random(3).randbytes(1_200_000))
    request.design = "ledger"
    with patch("ethernity.app.desk.printing.page_plan.lay_out_codes") as layout:
        count = count_backup(request, kept=kept)
        assert count.key != first.key
        assert work.take() == Work({"photo.raw": 1}, packs=1)
        request.paper_size = "LETTER"
        other = count_backup(request, kept=kept)
        assert other.key != count.key
        assert work.take() == Work()
        assert other == replace(count, key=other.key)
        assert other.over_by is not None

    layout.assert_not_called()
    assert count.plan is None
    assert count.problem is not None and count.problem.code == "BACKUP_TOO_LARGE"
    assert count.limit_bytes == MAX_CIPHERTEXT_BYTES
    assert count.packed_bytes is not None and 1_200_000 < count.packed_bytes < 1_202_000


def test_print_choices_change_estimated_pagination_and_execution_request(tmp_path: Path) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(Random(17).randbytes(6000))
    state = BackupRequest(input_paths=[path], qr_chunk_size=256)
    sentinel_request = state.estimate_request()
    assert sentinel_request is not None
    sentinel = _estimate(sentinel_request)
    state.design = "maritime"
    state.paper_size = "LETTER"
    maritime_request = state.estimate_request()
    assert maritime_request is not None
    maritime = _estimate(maritime_request)

    assert sentinel.qr_count == maritime.qr_count
    assert sentinel.backup_pages != maritime.backup_pages
    assert state.design == "maritime"
    assert state.paper_size == "LETTER"


def test_estimate_cache_ignores_recovery_secrets_and_rejects_stale_print_settings() -> None:
    state = BackupRequest(input_paths=[Path("note.txt")], passphrase="secret")
    request = state.estimate_request()
    assert request is not None
    assert request.passphrase is None
    state.output_dir = Path("elsewhere")
    state.passphrase = "new secret"
    state.recovery_method = "custom_shards"
    state.shard_count = 5
    assert state.estimate_request() == request

    state.paper_size = "LETTER"
    assert state.estimate_request() != request


# With a size that was kept


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> CountedWork:
    return count_work(monkeypatch)


def _fresh_size(state: BackupRequest) -> int:
    """Compare the cached byte count with a fresh pack, without laying out the same pages twice."""
    request = state.estimate_request()
    assert request is not None
    return packed_size(request, *settled_backup_request(request))


@pytest.fixture
def marked(tmp_path: Path) -> BackupRequest:
    """A long path and compressible data make both name and codec changes measurable."""
    folder = tmp_path / ("m" * 90)
    folder.mkdir()
    (folder / "data.bin").write_bytes(Random(5).randbytes(600) * 10)
    return BackupRequest(input_dirs=[folder])


@pytest.mark.parametrize("change", ["base dir", "marks", "rewrite settings", "new settings"])
def test_a_kept_size_is_not_used_for_a_backup_that_is_packed_another_way(
    marked: BackupRequest, tmp_path: Path, change: str, work: CountedWork
) -> None:
    kept = KeptSize()
    folder = marked.input_dirs[0]
    settings = tmp_path / "settings.toml"
    defaults = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    settings.write_text(defaults, encoding="utf-8")
    marked.config_path = settings
    first = count_backup(marked, kept=kept)
    assert work.take() == Work({"data.bin": 1}, packs=1)

    if change == "base dir":
        marked.base_dir = tmp_path
    elif change == "marks":
        marked.input_dirs = []
        marked.input_paths = [folder / "data.bin"]
    else:
        if change == "new settings":
            marked.config_path = tmp_path / "other.toml"
        raw = defaults.replace('payload_codec = "auto"', 'payload_codec = "raw"')
        marked.config_path.write_text(raw, encoding="utf-8")
        marked.design = "ledger"

    other = count_backup(marked, kept=kept)
    assert work.take() == Work({"data.bin": 1}, packs=1)
    assert other.key != first.key
    assert first.plan is not None and other.plan is not None
    assert other.packed_bytes == _fresh_size(marked)
    assert first.packed_bytes is not None and other.packed_bytes is not None
    assert first.packed_bytes != other.packed_bytes
    if change.endswith("settings"):
        assert first.packed_bytes < 6000 < other.packed_bytes


def test_packed_size_is_stable_across_timestamp_widths(marked: BackupRequest) -> None:
    config, plan = settled_backup_request(marked)
    # The first timestamp takes four fewer bytes when encoded as a CBOR float.
    with patch("ethernity.formats.document_codec.time") as clock:
        clock.time.return_value = 1_700_000_000
        before = packed_size(marked, config, plan)
        clock.time.return_value += 1
        assert packed_size(marked, config, plan) == before


def test_a_changed_folder_is_read_again(marked: BackupRequest, work: CountedWork) -> None:
    folder = marked.input_dirs[0]
    kept = KeptSize()
    first = count_backup(marked, kept=kept)
    assert work.take() == Work({"data.bin": 1}, packs=1)

    (folder / "new.bin").write_bytes(b"added")
    other = count_backup(marked, kept=kept)
    assert work.take() == Work({"data.bin": 1, "new.bin": 1}, packs=1)
    assert other.packed_bytes == _fresh_size(marked)
    assert other.plan is not None and other.packed_bytes != first.packed_bytes
    assert other.key != backup_count_key(marked.model_copy(update={"design": "ledger"}))


def test_changing_individual_marks_reloads_the_selected_files(
    marked: BackupRequest, work: CountedWork
) -> None:
    folder = marked.input_dirs[0]
    one, two = folder / "data.bin", folder / "other.bin"
    two.write_bytes(b"other")
    request = BackupRequest(input_paths=[one])
    kept = KeptSize()
    prior = count_backup(request, kept=kept)
    assert work.take() == Work({one.name: 1}, packs=1)
    for path, include, files in ((two, True, (one, two)), (one, False, (two,))):
        assert edit_files(request, (path,), include) is None
        found = count_backup(request, kept=kept)
        assert work.take() == Work({file.name: 1 for file in files}, packs=1)
        assert found.key != prior.key
        assert found.packed_bytes == _fresh_size(request)
        assert found.plan is not None
        work.take()
        prior = found


@pytest.mark.skipif(sys.platform == "win32", reason="ctime is when it was made")
@pytest.mark.parametrize("during", [False, True], ids=["marked file", "during folder count"])
def test_an_edit_that_preserves_size_and_time_is_noticed(
    marked: BackupRequest, work: CountedWork, during: bool
) -> None:
    kept = KeptSize()
    path = marked.input_dirs[0] / "data.bin"

    def edit() -> None:
        edit_in_place(path, bytes(6000))

    if during:
        work.after_the_next_read(path, edit)
    else:
        marked = BackupRequest(input_paths=[path])
    first = count_backup(marked, kept=kept)
    assert work.take() == Work({path.name: 1}, packs=1)
    if not during:
        edit()

    marked.paper_size = "LETTER"
    other = count_backup(marked, kept=kept)
    assert work.take() == Work({path.name: 1}, packs=1)
    assert other.key != first.key
    assert other.packed_bytes == _fresh_size(marked)
    assert other.plan is not None and other.packed_bytes != first.packed_bytes


def test_too_much_is_refused_before_any_file_is_read(
    marked: BackupRequest, work: CountedWork
) -> None:
    kept = KeptSize()
    before = count_backup(marked, kept=kept)
    assert before.plan is not None
    work.take()
    video = marked.input_dirs[0] / "video.bin"
    with video.open("wb") as file:
        file.truncate(MAX_DECOMPRESSED_PAYLOAD_BYTES + 1)
    for paper in ("LETTER", "A5"):
        marked.paper_size = paper
        count = count_backup(marked, kept=kept)
        assert work.take() == Work()
        assert count.key != before.key and count.plan is None
        assert count.problem is not None and count.problem.code == "BACKUP_TOO_MANY_BYTES"
        before = count
    video.unlink()
    marked.design = "ledger"
    retried = count_backup(marked, kept=kept)
    assert retried.key != before.key
    assert retried.packed_bytes == _fresh_size(marked)
    assert retried.plan is not None


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="requires file permissions"
)
def test_a_file_that_can_no_longer_be_read_is_reported(marked: BackupRequest) -> None:
    kept = KeptSize()
    first = count_backup(marked, kept=kept)
    assert first.plan is not None
    path = marked.input_dirs[0] / "data.bin"
    path.chmod(0)
    try:
        marked.design = "ledger"
        count = count_backup(marked, kept=kept)
        assert count.key != first.key
        assert count == count_backup(marked)
        assert count.plan is None and count.problem is not None
    finally:
        path.chmod(0o600)


def test_backup_rejects_invalid_print_and_shard_settings_on_assignment() -> None:
    request = BackupRequest()
    with pytest.raises(ValueError, match="QR chunk size"):
        request.model_copy().qr_chunk_size = 0
    with pytest.raises(ValueError, match="recovery document threshold"):
        request.model_copy().shard_threshold = 0
