"""Produce and publish recovery sheets for Add Files and Replace."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ethernity.config import AppConfig
from ethernity.core.execution_control import cancellation_point
from ethernity.crypto.sharding import ShardPayload, split_passphrase
from ethernity.crypto.signing import derive_public_key
from ethernity.jobs.shared.events import Phase, report, report_checked_page, report_render_page
from ethernity.jobs.shared.outputs import (
    commit_prepared_output_dir,
    discard_prepared_output_dir,
    ensure_directory,
)
from ethernity.jobs.shared.recovery.keys import RecoveryTrust
from ethernity.jobs.shared.shard_rendering import ShardRenderContext, render_shard_documents
from ethernity.publication import create_sibling_staging_dir
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin


@dataclass(frozen=True)
class SheetCredentials:
    """Credentials for new sheets must belong to the authenticated root."""

    trust: RecoveryTrust
    passphrase: str = field(repr=False)
    signing_seed: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if self.trust.allow_unsigned or derive_public_key(self.signing_seed) != self.trust.sign_pub:
            raise ValueError("signing key does not match the authenticated backup")

    def passphrase_shards(self, *, threshold: int, count: int) -> list[ShardPayload]:
        assert self.trust.sign_pub is not None
        return split_passphrase(
            self.passphrase,
            threshold=threshold,
            shares=count,
            doc_hash=self.trust.doc_hash,
            sign_priv=self.signing_seed,
            sign_pub=self.trust.sign_pub,
        )


def require_unused_sheet_folder(path: str | Path) -> Path:
    """Return an unused replacement-recovery output path or raise."""

    resolved = Path(path).expanduser()
    if resolved.exists() or resolved.is_symlink():
        raise ValueError(
            f"output directory already exists: {resolved}; "
            "choose a new folder for replacement shards"
        )
    return resolved


def publish_shards(
    shard_payloads: Sequence[ShardPayload],
    signing_key_payloads: Sequence[ShardPayload] = (),
    *,
    doc_id: bytes,
    config: AppConfig,
    output_dir: Path,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Stage both groups together and return only committed paths."""

    report(Phase.OUTPUT)
    output_dir = require_unused_sheet_folder(output_dir)
    ensure_directory(output_dir.parent, exist_ok=True)
    staging_output_dir = str(create_sibling_staging_dir(output_dir))
    try:
        render_service = RenderService(
            config, on_page=report_render_page, on_checked_page=report_checked_page
        )
        qr_payload_codec = config.cli_defaults.backup.qr_payload_codec
        cancellation_point()
        report(Phase.RENDER)
        shard_paths, signing_key_shard_paths = render_shard_documents(
            shard_payloads,
            signing_key_payloads,
            context=ShardRenderContext(
                doc_id=doc_id,
                output_dir=staging_output_dir,
                render_service=render_service,
                qr_payload_codec=qr_payload_codec,
                origin=DocumentOrigin(kind="replacement_recovery"),
            ),
        )
        commit_prepared_output_dir(staging_output_dir, output_dir)
    except BaseException:
        discard_prepared_output_dir(staging_output_dir)
        raise

    return (
        tuple(output_dir / Path(path).name for path in shard_paths),
        tuple(output_dir / Path(path).name for path in signing_key_shard_paths),
    )
