from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from random import Random

import pytest
from pypdf import PdfReader

from ethernity.config import load_app_config
from ethernity.config.paths import DEFAULT_CONFIG_PATH
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.designs import list_design_definitions, supported_paper_size_names
from ethernity.render.service import RenderService
from ethernity.render.types import RenderedDocumentSummary, RenderInputs
from ethernity.tasks.backup import BackupTaskState
from ethernity.tasks.backup_estimate import BackupEstimate, BackupTooLarge, estimate_backup
from ethernity.tasks.kept_size import KeptSize
from ethernity.workflows.shared.requests import BackupRequest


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
    state = BackupTaskState(input_dirs=[tmp_path / "records"])
    request = state.estimate_request()
    assert request is not None

    estimate = estimate_backup(request)

    assert estimate.backup_pages == 1
    assert estimate.qr_count == 2
    assert sorted(path.name for path in nested.iterdir()) == ["a.txt", "b.txt"]


def _design_and_paper() -> list[tuple[str, str]]:
    return [
        (name, paper)
        for name, definition in list_design_definitions().items()
        for paper in supported_paper_size_names(name, doc_types=definition.documents)
    ]


@pytest.mark.usefixtures("reuse_qr_images")
@pytest.mark.parametrize(("design", "paper"), _design_and_paper())
def test_estimate_has_the_pages_that_the_real_codes_need(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, design: str, paper: str
) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(Random(5).randbytes(9000))
    planned: list[RenderInputs] = []

    def plan(inputs: RenderInputs) -> RenderedDocumentSummary:
        planned.append(inputs)
        return plan_document_summary(inputs)

    monkeypatch.setattr("ethernity.tasks.backup_estimate.plan_document_summary", plan)
    request = BackupTaskState(
        input_paths=[path], design=design, paper_size=paper, qr_chunk_size=200
    ).estimate_request()
    assert request is not None

    estimate = estimate_backup(request)

    (inputs,) = planned
    codes = RenderService(load_app_config(DEFAULT_CONFIG_PATH)).build_qr_payloads(inputs.frames)
    real = plan_document_summary(replace(inputs, qr_payloads=codes))
    assert estimate.backup_pages == real.page_count > 1
    assert estimate.qr_count == len(codes)


def test_estimate_makes_no_real_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Counting pages must not build every code")

    path = tmp_path / "note.txt"
    path.write_text("note")
    monkeypatch.setattr(RenderService, "build_qr_payloads", forbidden)
    request = BackupTaskState(input_paths=[path]).estimate_request()
    assert request is not None

    assert estimate_backup(request).backup_pages == 1


def test_too_much_for_paper_says_how_much_in_the_same_words_as_before(tmp_path: Path) -> None:
    path = tmp_path / "photo.raw"
    path.write_bytes(Random(3).randbytes(1_200_000))
    request = BackupTaskState(input_paths=[path]).estimate_request()
    assert request is not None

    with pytest.raises(BackupTooLarge) as caught:
        estimate_backup(request)

    assert caught.value.limit == MAX_CIPHERTEXT_BYTES
    assert 1_200_000 < caught.value.size < 1_202_000
    assert str(caught.value) == (
        "Estimated backup exceeds the encrypted size limit (1048576 bytes)."
    )


def test_estimate_tells_the_size_after_encryption(tmp_path: Path) -> None:
    path = tmp_path / "note.txt"
    path.write_text("note")
    request = BackupTaskState(input_paths=[path]).estimate_request()
    assert request is not None

    estimate = estimate_backup(request)

    assert estimate.encrypted_bytes is not None
    assert estimate.encrypted_bytes > path.stat().st_size
    assert BackupEstimate(1, 2).encrypted_bytes is None


def test_print_choices_change_estimated_pagination_and_execution_request(tmp_path: Path) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(Random(17).randbytes(6000))
    state = BackupTaskState(input_paths=[path], qr_chunk_size=256)
    sentinel_request = state.estimate_request()
    assert sentinel_request is not None
    sentinel = estimate_backup(sentinel_request)
    state.design = "maritime"
    state.paper_size = "LETTER"
    maritime_request = state.estimate_request()
    assert maritime_request is not None
    maritime = estimate_backup(maritime_request)

    assert sentinel.qr_count == maritime.qr_count
    assert sentinel.backup_pages != maritime.backup_pages
    assert state.to_backup_request().design == "maritime"
    assert state.to_backup_request().paper_size == "LETTER"


def test_estimate_cache_ignores_recovery_secrets_and_rejects_stale_print_settings() -> None:
    state = BackupTaskState(input_paths=[Path("note.txt")], passphrase="secret")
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


def test_estimate_matches_generated_main_pages_and_result_reports_final_counts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "records.bin"
    path.write_bytes(Random(37).randbytes(6000))
    state = BackupTaskState(
        input_paths=[path],
        output_dir=tmp_path / "documents",
        recovery_method="single_phrase",
        passphrase="fixture recovery passphrase",
        design="maritime",
        paper_size="LETTER",
        qr_chunk_size=256,
    )
    request = state.estimate_request()
    assert request is not None
    estimate = estimate_backup(request)

    result = state.execute()

    page_counts = {path: len(PdfReader(path).pages) for path in result.output_paths}
    main_path = next(path for path in result.output_paths if path.name == "qr_document.pdf")
    details = {detail.key: detail.value for detail in result.details}
    assert page_counts[main_path] == estimate.backup_pages == details["backup_pages"]
    assert details["printed_pages"] == sum(page_counts.values())
    assert details["documents"] == len(result.output_paths)


# With a size that was kept


def _marked(folder: Path) -> BackupRequest:
    """Ask for the pages of a folder with one file. The folder has a long name."""

    marked = folder / ("m" * 90)
    marked.mkdir()
    (marked / "data.bin").write_bytes(Random(5).randbytes(600) * 10)
    return BackupRequest(input_dirs=(marked,))


def _raw_settings(request: BackupRequest) -> BackupRequest:
    settings = Path(request.input_dirs[0]).with_name("settings.toml")
    text = DEFAULT_CONFIG_PATH.read_text(encoding="utf-8")
    raw = text.replace('\npayload_codec = "auto"', '\npayload_codec = "raw"')
    assert raw != text
    settings.write_text(raw, encoding="utf-8")
    return replace(request, config_path=settings)


def _the_file_itself(request: BackupRequest) -> BackupRequest:
    """Mark the file and not its folder, so that the name of the folder is not in the backup."""

    marked = Path(request.input_dirs[0])
    return replace(request, input_dirs=(), input_paths=(marked / "data.bin",))


@pytest.mark.parametrize(
    "change",
    [
        lambda request: replace(request, sealed=True),
        lambda request: replace(request, base_dir=Path(request.input_dirs[0]).parent),
        _raw_settings,
        _the_file_itself,
    ],
    ids=["sealed", "base dir", "codec", "marks"],
)
def test_a_kept_size_is_not_used_for_a_backup_that_is_packed_another_way(
    tmp_path: Path, change: Callable[[BackupRequest], BackupRequest]
) -> None:
    kept = KeptSize()
    request = _marked(tmp_path)
    first = estimate_backup(request, kept)
    other = change(request)

    assert estimate_backup(other, kept) == estimate_backup(other) != first


def test_a_kept_size_does_not_hide_a_choice_that_is_not_allowed(tmp_path: Path) -> None:
    kept = KeptSize()
    request = _marked(tmp_path)
    estimate_backup(request, kept)

    with pytest.raises(ValueError, match="qr chunk size"):
        estimate_backup(replace(request, qr_chunk_size=0), kept)
    with pytest.raises(ValueError, match="recovery threshold"):
        estimate_backup(replace(request, shard_threshold=2), kept)
