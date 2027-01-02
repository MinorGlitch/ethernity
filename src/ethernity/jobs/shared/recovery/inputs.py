#!/usr/bin/env python3
# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

"""Load recovery, authentication, and shard frames from workflow inputs."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from ethernity.core.paths import expand_user_path, expand_user_paths
from ethernity.crypto.sharding import KEY_TYPE_PASSPHRASE, decode_shard_payload
from ethernity.encoding.fallback_text import format_fallback_error
from ethernity.encoding.framing import Frame, FrameType
from ethernity.jobs.shared.events import Phase, report
from ethernity.jobs.shared.recovery import frame_inputs
from ethernity.jobs.shared.recovery.constants import (
    RECOVERY_QR_TEXT_LABEL,
    RECOVERY_SCAN_LABEL,
)


@dataclass(frozen=True)
class ParsedRecoveryText:
    text: str | None = field(repr=False)
    allow_unsigned: bool
    frames: tuple[Frame, ...] = field(default=(), repr=False)
    error: str | None = None

    @classmethod
    def parse(cls, text: str | None, *, allow_unsigned: bool = False) -> ParsedRecoveryText:
        if not text:
            return cls(text, allow_unsigned)
        try:
            result = frame_inputs.frames_from_fallback_text(text, allow_invalid_auth=allow_unsigned)
        except ValueError as exc:
            return cls(text, allow_unsigned, error=str(exc))
        return cls(text, allow_unsigned, frames=tuple(result.frames))

    def require_frames(self) -> tuple[Frame, ...]:
        if self.error is not None:
            raise ValueError(self.error)
        return self.frames


class RecoveryInputs(BaseModel):
    """The sources and credentials selected for opening an existing backup."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    source_paths: list[Path] = Field(default_factory=list)
    recovery_text: str | None = Field(default=None, repr=False)
    recovery_text_file: Path | None = None
    payloads_file: Path | None = None
    auth_text_file: Path | None = None
    auth_payloads_file: Path | None = None
    passphrase: str | None = Field(default=None, repr=False)
    recovery_documents: list[Path] = Field(default_factory=list)
    recovery_payload_files: list[Path] = Field(default_factory=list)

    _parsed_text: ParsedRecoveryText | None = PrivateAttr(default=None)

    @property
    def has_source(self) -> bool:
        return bool(
            self.source_paths or self.recovery_text or self.recovery_text_file or self.payloads_file
        )

    @property
    def source_files_by_role(self) -> tuple[Path | None, ...]:
        """Keep empty slots so using the same path for a different purpose invalidates caches."""
        return (
            self.recovery_text_file,
            self.payloads_file,
            self.auth_text_file,
            self.auth_payloads_file,
            *self.source_paths,
        )

    def parsed_recovery_text(self, *, allow_unsigned: bool = False) -> ParsedRecoveryText:
        parsed = self._parsed_text
        if parsed is None or (parsed.text, parsed.allow_unsigned) != (
            self.recovery_text,
            allow_unsigned,
        ):
            parsed = ParsedRecoveryText.parse(self.recovery_text, allow_unsigned=allow_unsigned)
            self._parsed_text = parsed
        return parsed

    def prefer_pasted_text(self) -> RecoveryInputs:
        """Restore and Replace use pasted text instead of its original file."""
        if self.recovery_text and self.recovery_text_file is not None:
            return self.model_copy(update={"recovery_text_file": None})
        return self


def load_recovery_frames(
    args: RecoveryInputs,
    *,
    allow_unsigned: bool,
    include_recovery_sheets: bool = False,
) -> tuple[list[Frame], str | None, str | None]:
    """Load primary recovery frames from fallback text, payload lists, scans, or mixed inputs."""

    report(Phase.SOURCE)
    fallback_file = expand_user_path(args.recovery_text_file)
    payloads_file = expand_user_path(args.payloads_file)
    scan = expand_user_paths(args.source_paths)
    sources: list[tuple[str, str, list[Frame]]] = []

    pasted = args.parsed_recovery_text(allow_unsigned=allow_unsigned).require_frames()
    if pasted:
        sources.append(("Pasted recovery text", "in memory", list(pasted)))
    if fallback_file:
        sources.append(
            (
                "Recovery text",
                fallback_file,
                _load_recovery_fallback(fallback_file, allow_unsigned=allow_unsigned),
            )
        )
    if payloads_file:
        try:
            sources.append(
                (
                    RECOVERY_QR_TEXT_LABEL,
                    payloads_file,
                    frame_inputs.frames_from_payloads(payloads_file),
                )
            )
        except ValueError as exc:
            raise ValueError(frame_inputs.format_recovery_input_error(exc)) from exc
    if scan:
        sources.append(
            (
                RECOVERY_SCAN_LABEL,
                ", ".join(scan),
                _load_recovery_scan(scan, include_recovery_sheets=include_recovery_sheets),
            )
        )
    if not sources:
        raise ValueError("recovery text, a payloads file, or a scan is required")
    if len(sources) == 1:
        input_label, input_detail, frames = sources[0]
    else:
        input_label = "Recovery inputs"
        input_detail = "; ".join(f"{label}: {detail}" for label, detail, _frames in sources)
        frames = [frame for _label, _detail, source_frames in sources for frame in source_frames]
    return frames, input_label, input_detail


def _load_recovery_fallback(path: str, *, allow_unsigned: bool) -> list[Frame]:
    try:
        return list(
            frame_inputs.frames_from_fallback(
                path,
                allow_invalid_auth=allow_unsigned,
                notice_sink=report,
            ).frames
        )
    except ValueError as exc:
        if path == "-" and "no recovery lines found" in str(exc).lower():
            raise ValueError(
                "No recovery input found on stdin. Provide recovery text, a payloads file, "
                "a scan, or non-empty stdin."
            ) from exc
        raise ValueError(format_fallback_error(exc, context="Recovery text")) from exc


def _load_recovery_scan(paths: list[str], *, include_recovery_sheets: bool) -> list[Frame]:
    try:
        if include_recovery_sheets:
            return frame_inputs.frames_from_scan(paths)
        return list(frame_inputs.recovery_frames_from_scan(paths, notice_sink=report).frames)
    except frame_inputs.NoQrFramesError as exc:
        # The type stays, so that a caller can tell an empty scan from a damaged file.
        raise frame_inputs.NoQrFramesError(frame_inputs.format_recovery_input_error(exc)) from exc
    except ValueError as exc:
        raise ValueError(frame_inputs.format_recovery_input_error(exc)) from exc


def route_document_frames(
    frames: list[Frame],
    shard_frames: list[Frame],
    *,
    passphrase: str | None,
) -> tuple[list[Frame], list[Frame]]:
    """Route decoded document roles while retaining normal shard binding validation.

    An explicit passphrase remains the chosen unlock method. Sheets discovered in a
    collection are used when no passphrase was supplied; explicit conflicting unlock
    inputs still reach the existing mutual-exclusion checks.
    """

    recovery_frames = [frame for frame in frames if frame.frame_type != FrameType.KEY_DOCUMENT]
    detected_shards = (
        document_sheet_frames(frames, key_type=KEY_TYPE_PASSPHRASE) if not passphrase else []
    )
    return recovery_frames, [*shard_frames, *detected_shards]


def document_sheet_frames(frames: list[Frame], *, key_type: str) -> list[Frame]:
    """Identify decoded sheet roles without treating their contents as authenticated."""

    return [
        frame
        for frame in frames
        if frame.frame_type == FrameType.KEY_DOCUMENT
        and decode_shard_payload(frame.data).key_type == key_type
    ]


def load_extra_auth_frames(
    args: RecoveryInputs,
    *,
    allow_unsigned: bool,
) -> list[Frame]:
    """Load extra AUTH frames from optional auth-specific inputs."""

    report(Phase.AUTHENTICATION)
    auth_fallback_file = expand_user_path(args.auth_text_file)
    auth_payloads_file = expand_user_path(args.auth_payloads_file)
    extra_auth_frames: list[Frame] = []
    if auth_fallback_file:
        try:
            extra_auth_frames.extend(
                frame_inputs.auth_frames_from_fallback(
                    auth_fallback_file,
                    allow_invalid_auth=allow_unsigned,
                    notice_sink=report,
                ).frames
            )
        except ValueError as exc:
            raise ValueError(format_fallback_error(exc, context="Auth recovery text")) from exc
    if auth_payloads_file:
        extra_auth_frames.extend(frame_inputs.auth_frames_from_payloads(auth_payloads_file))
    return extra_auth_frames


def load_shard_frames(payload_files: Sequence[Path], documents: Sequence[Path]) -> list[Frame]:
    """Load explicitly selected shards from exported payloads and scanned pages."""

    report(Phase.UNLOCK)
    shard_payloads_file = expand_user_paths(payload_files)
    shard_scan = expand_user_paths(documents)
    shard_frames: list[Frame] = []
    for path in shard_payloads_file:
        try:
            shard_frames.extend(frame_inputs.frames_from_payloads(path, label="shard text lines"))
        except ValueError as exc:
            raise ValueError(frame_inputs.format_shard_input_error(exc)) from exc
    if shard_scan:
        try:
            shard_frames.extend(
                frame_inputs.shard_frames_from_scan(
                    shard_scan,
                    notice_sink=report,
                ).frames
            )
        except ValueError as exc:
            raise ValueError(frame_inputs.format_shard_input_error(exc)) from exc
    if (shard_payloads_file or shard_scan) and not shard_frames:
        raise ValueError("no shard text lines found; check shard inputs and try again")
    return shard_frames


__all__ = [
    "RecoveryInputs",
    "ParsedRecoveryText",
    "load_extra_auth_frames",
    "load_recovery_frames",
    "load_shard_frames",
    "route_document_frames",
    "document_sheet_frames",
]
