"""Read-only file and print estimates using the backup encoder and measured renderer."""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from ethernity.config import AppConfig
from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES
from ethernity.core.execution_control import cancellation_point
from ethernity.core.models import DocumentPlan
from ethernity.crypto import signing
from ethernity.encoding import framing
from ethernity.encoding.chunking import chunk_payload
from ethernity.formats.manifest import BackupFile
from ethernity.qr.capacity import choose_frame_chunk_size
from ethernity.render.backend_dispatch import plan_document_summary
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin
from ethernity.tasks.kept_size import COUNTED_AS_MADE_AT, KeptSize
from ethernity.workflows.backup.service import settled_backup_request
from ethernity.workflows.shared.file_inputs import load_input_files
from ethernity.workflows.shared.requests import BackupRequest
from ethernity.workflows.shared.source_files import source_files_version
from ethernity.workflows.shared.standalone import (
    encode_standalone_backup,
    standalone_ciphertext_bytes,
)


class BackupTooLarge(ValueError):
    """More than one backup can hold. ``size`` and ``limit`` are bytes after encryption."""

    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"Estimated backup exceeds the encrypted size limit ({limit} bytes).")
        self.size = size
        self.limit = limit


@dataclass(frozen=True, slots=True)
class BackupEstimate:
    """Exact input totals and estimated main-document pagination, without encryption.

    ``encrypted_bytes`` is the expected size after encryption, which is what has to fit on paper.
    """

    backup_pages: int
    qr_count: int
    encrypted_bytes: int | None = None


def estimate_backup(request: BackupRequest, kept: KeptSize | None = None) -> BackupEstimate:
    """Load and compress the selected files, then measure estimated QR pages.

    With ``kept`` the files are not loaded again while nothing that decides their packed size has
    changed. The settings and the choices are checked and the pages are measured every time.

    This performs no KDF, encryption, secret generation, or filesystem writes. Pagination
    uses the chosen design's real measured planner. The synthetic frame data has the
    expected encrypted length; it cannot be used to recover any input file.
    """

    cancellation_point()
    config, plan = settled_backup_request(request)
    pack = partial(_packed_bytes, request, config, plan)
    name = partial(_name_of_packed, request, config, plan)
    ciphertext_size = pack() if kept is None else kept.of(name, pack)
    if ciphertext_size > MAX_CIPHERTEXT_BYTES:
        raise BackupTooLarge(ciphertext_size, MAX_CIPHERTEXT_BYTES)
    return lay_out_codes(ciphertext_size, config, DocumentOrigin(kind="root_backup"))


def _name_of_packed(request: BackupRequest, config: AppConfig, plan: DocumentPlan) -> Hashable:
    """Everything that decides the packed bytes. Looks at every marked file, but reads none."""

    marked = (*request.input_paths, *request.input_dirs)
    places = (*marked, *(() if request.base_dir is None else (request.base_dir,)))
    return (
        tuple(request.input_paths),
        tuple(request.input_dirs),
        request.base_dir,
        # The names inside the backup come from where these lead to.
        tuple(Path(place).expanduser().resolve() for place in places),
        config.cli_defaults.backup.payload_codec,
        plan.sealed,
        plan.signing_seed_mode,
        source_files_version(marked),
    )


def _packed_bytes(request: BackupRequest, config: AppConfig, plan: DocumentPlan) -> int:
    """Read and compress the marked files. Returns only how large they are after encryption."""

    cancellation_point()
    files, _, input_origin, input_roots = load_input_files(
        request.input_paths, request.input_dirs, request.base_dir, allow_stdin=True
    )
    document, _ = encode_standalone_backup(
        [BackupFile(path=item.relative_path, data=item.data, mtime=item.mtime) for item in files],
        sealed=plan.sealed,
        signing_seed=None if plan.sealed else bytes(32),
        input_origin=input_origin,
        input_roots=input_roots,
        payload_codec_mode=config.cli_defaults.backup.payload_codec,
        created_at=COUNTED_AS_MADE_AT,
    )
    cancellation_point()
    return standalone_ciphertext_bytes(len(document))


def lay_out_codes(
    ciphertext_size: int, config: AppConfig, origin: DocumentOrigin
) -> BackupEstimate:
    """Measure the pages of as many codes as an encrypted backup of this size has."""

    doc_id = bytes(framing.DOC_ID_LEN)
    codec = config.cli_defaults.backup.qr_payload_codec
    chunk_size = choose_frame_chunk_size(
        ciphertext_size,
        preferred_chunk_size=config.qr_chunk_size,
        doc_id=doc_id,
        frame_type=framing.FrameType.MAIN_DOCUMENT,
        qr_config=config.qr_config,
        payload_codec=codec,
    )
    cancellation_point()
    frames = chunk_payload(
        b"\xff" * ciphertext_size,
        doc_id=doc_id,
        frame_type=framing.FrameType.MAIN_DOCUMENT,
        chunk_size=chunk_size,
    )
    auth_payload = signing.encode_auth_payload(bytes(32), sign_pub=bytes(32), signature=bytes(64))
    frames.append(
        framing.Frame(
            version=framing.VERSION,
            frame_type=framing.FrameType.AUTH,
            doc_id=doc_id,
            index=0,
            total=1,
            data=auth_payload,
        )
    )
    cancellation_point()
    service = RenderService(config)
    inputs = service.qr_inputs(
        frames,
        "unused-backup-estimate.pdf",
        # The pages depend on how many codes there are, not on what is in them.
        qr_payloads=("code",) * len(frames),
        origin=origin,
    )
    cancellation_point()
    summary = plan_document_summary(inputs)
    cancellation_point()
    return BackupEstimate(
        backup_pages=summary.page_count,
        qr_count=len(frames),
        encrypted_bytes=ciphertext_size,
    )


__all__ = ["BackupEstimate", "BackupTooLarge", "estimate_backup", "lay_out_codes"]
