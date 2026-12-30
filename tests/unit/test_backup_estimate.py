from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from random import Random
from unittest.mock import patch

import pytest

from ethernity.app.desk.printing.backup_estimate import (
    BackupEstimate,
    lay_out_codes,
    packed_size,
)
from ethernity.app.desk.printing.page_plan import count_backup
from ethernity.config import load_app_config
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.jobs.backup.request import BackupRequest
from ethernity.jobs.backup.service import settled_backup_request
from ethernity.jobs.shared.kept_size import KeptSize
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, RenderedDocumentSummary, RenderInputs


def _estimate(request: BackupRequest, kept: KeptSize | None = None) -> BackupEstimate:
    config, plan = settled_backup_request(request)
    size = packed_size(request, config, plan, kept=kept)
    return lay_out_codes(size, config, DocumentOrigin(kind="root_backup"))


def test_backup_estimate_counts_nested_files_and_uses_compression_without_encryption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested = tmp_path / "records" / "year"
    nested.mkdir(parents=True)
    (nested / "a.txt").write_bytes(b"a" * 5000)
    (nested / "b.txt").write_bytes(b"b" * 4000)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Print estimation must not encrypt, generate secrets, or write PDFs")

    monkeypatch.setattr("ethernity.crypto.age_runtime._encrypt_with_pyrage", forbidden)
    monkeypatch.setattr("ethernity.crypto.signing.generate_signing_keypair", forbidden)
    monkeypatch.setattr("ethernity.render.direct_pdf.surface.FpdfSurface.output", forbidden)
    state = BackupRequest(input_dirs=[tmp_path / "records"])
    request = state.estimate_request()
    assert request is not None

    estimate = _estimate(request)

    assert estimate.backup_pages == 1
    assert estimate.qr_count == 2
    assert sorted(path.name for path in nested.iterdir()) == ["a.txt", "b.txt"]


@pytest.mark.usefixtures("reuse_qr_images")
@pytest.mark.parametrize(
    ("design", "paper"), [("sentinel", "A4"), ("maritime", "LETTER"), ("archive", "A5")]
)
def test_estimate_has_the_pages_that_the_real_codes_need(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, design: str, paper: str
) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(Random(5).randbytes(9000))
    planned: list[RenderInputs] = []

    def plan(inputs: RenderInputs) -> RenderedDocumentSummary:
        planned.append(inputs)
        return plan_document_summary(inputs)

    monkeypatch.setattr("ethernity.app.desk.printing.backup_estimate.plan_document_summary", plan)
    request = BackupRequest(
        input_paths=[path], design=design, paper_size=paper, qr_chunk_size=200
    ).estimate_request()
    assert request is not None

    estimate = _estimate(request)

    (inputs,) = planned
    codes = RenderService(load_app_config(DEFAULT_CONFIG_PATH)).build_qr_payloads(inputs.frames)
    real = plan_document_summary(replace(inputs, qr_payloads=codes))
    assert estimate.backup_pages == real.page_count > 1
    assert estimate.qr_count == len(codes)


def test_estimate_tells_the_size_after_encryption_and_makes_no_real_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Counting pages must not build every code")

    path = tmp_path / "note.txt"
    path.write_text("note")
    monkeypatch.setattr(RenderService, "build_qr_payloads", forbidden)
    request = BackupRequest(input_paths=[path]).estimate_request()
    assert request is not None

    estimate = _estimate(request)

    assert estimate.backup_pages == 1
    assert estimate.encrypted_bytes is not None
    assert estimate.encrypted_bytes > path.stat().st_size


def test_an_oversized_backup_never_reaches_qr_layout(tmp_path: Path) -> None:
    path = tmp_path / "photo.raw"
    path.write_bytes(Random(3).randbytes(1_200_000))
    with patch("ethernity.app.desk.printing.page_plan.lay_out_codes") as layout:
        count = count_backup(BackupRequest(input_paths=[path]))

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


def _marked(folder: Path) -> BackupRequest:
    """Ask for the pages of a folder with one file. The folder has a long name."""

    marked = folder / ("m" * 90)
    marked.mkdir()
    (marked / "data.bin").write_bytes(Random(5).randbytes(600) * 10)
    return BackupRequest(input_dirs=[marked])


def _raw_settings(request: BackupRequest) -> BackupRequest:
    settings = Path(request.input_dirs[0]).with_name("settings.toml")
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    raw = text.replace('\npayload_codec = "auto"', '\npayload_codec = "raw"')
    assert raw != text
    settings.write_text(raw, encoding="utf-8")
    return request.model_copy(update={"config_path": settings})


def _the_file_itself(request: BackupRequest) -> BackupRequest:
    """Mark the file and not its folder, so that the name of the folder is not in the backup."""

    marked = Path(request.input_dirs[0])
    return request.model_copy(update={"input_dirs": [], "input_paths": [marked / "data.bin"]})


@pytest.mark.parametrize(
    "change",
    [
        lambda request: request.model_copy(update={"base_dir": request.input_dirs[0].parent}),
        _raw_settings,
        _the_file_itself,
    ],
    ids=["base dir", "codec", "marks"],
)
def test_a_kept_size_is_not_used_for_a_backup_that_is_packed_another_way(
    tmp_path: Path, change: Callable[[BackupRequest], BackupRequest]
) -> None:
    kept = KeptSize()
    request = _marked(tmp_path)
    first = _estimate(request, kept)
    other = change(request)

    assert _estimate(other, kept) == _estimate(other) != first


def test_a_kept_size_does_not_hide_a_choice_that_is_not_allowed(tmp_path: Path) -> None:
    kept = KeptSize()
    request = _marked(tmp_path)
    _estimate(request, kept)

    with pytest.raises(ValueError, match="QR chunk size"):
        request.model_copy().qr_chunk_size = 0
    with pytest.raises(ValueError, match="recovery document threshold"):
        request.model_copy().shard_threshold = 0
