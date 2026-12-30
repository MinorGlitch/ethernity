"""Inputs shared by jobs that read and unlock an existing backup.

Paths accept strings or pathlib paths, including the stdin sentinel. Collections
are read-only sequences; input loaders normalize them when opening the sources.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass
from pathlib import Path

from ethernity.encoding.framing import Frame


@dataclass(frozen=True, slots=True)
class RecoveryRequest:
    """A recovery selection with keyword-only unlock and authentication inputs."""

    config_path: str | Path | None = None
    paper_size: str | None = None
    frames: Sequence[Frame] = ()
    recovery_text_file: str | Path | None = None
    payloads_file: str | Path | None = None
    scan_paths: Sequence[str | Path] = ()
    auth_frames: Sequence[Frame] = ()
    extension_index: int | None = None
    extension_doc_hash: str | None = None
    expected_head_doc_hash: str | None = None
    output_path: str | Path | None = None
    output_is_directory: bool = False
    allow_unsigned: bool = False

    _: KW_ONLY
    passphrase: str | None = None
    shard_text_files: Sequence[str | Path] = ()
    shard_payload_files: Sequence[str | Path] = ()
    shard_scan_paths: Sequence[str | Path] = ()
    shard_frames: Sequence[Frame] = ()
    auth_text_file: str | Path | None = None
    auth_payloads_file: str | Path | None = None
