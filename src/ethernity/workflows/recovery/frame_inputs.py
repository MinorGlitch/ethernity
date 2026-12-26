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

"""Read and classify recovery frames from text, payload, and scan inputs."""

from __future__ import annotations

import errno
import os
import stat as stat_module
import sys
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import BinaryIO, Protocol

from ethernity.core.bounds import MAX_QR_PAYLOAD_CHARS, MAX_RECOVERY_TEXT_BYTES
from ethernity.core.paths import expand_user_path, expand_user_paths
from ethernity.encoding.fallback_text import (
    contains_fallback_markers as _contains_fallback_markers,
    filter_fallback_lines as _filter_fallback_lines,
    parse_fallback_frame as _parse_fallback_frame,
    split_fallback_sections as _split_fallback_sections,
)
from ethernity.encoding.framing import Frame, FrameType, decode_frame
from ethernity.encoding.qr_payloads import decode_qr_payload
from ethernity.qr.scan import (
    NoQrPayloadsError,
    QrScanError,
    ScannedQrPayload,
    ScanStore,
    scan_qr_payloads_with_sources,
)
from ethernity.workflows.shared import issue_codes
from ethernity.workflows.shared.events import emit_phase, emit_progress
from ethernity.workflows.shared.notices import WorkflowNotice, WorkflowNoticeSink
from ethernity.workflows.shared.streams import StreamSizeLimitError, read_bounded_bytes


@dataclass(frozen=True)
class FrameInputResult:
    """Decoded frames plus non-fatal input notices."""

    frames: tuple[Frame, ...]
    notices: tuple[WorkflowNotice, ...] = ()


def _result(
    frames: list[Frame],
    notices: list[WorkflowNotice],
    notice_sink: WorkflowNoticeSink | None,
) -> FrameInputResult:
    result = FrameInputResult(frames=tuple(frames), notices=tuple(notices))
    if notice_sink is not None:
        for notice in result.notices:
            notice_sink(notice)
    return result


class ScanListener(Protocol):
    """Is told of each file that is scanned. What a scan returns or raises stays the same."""

    def started(self, path: Path) -> None:
        """The file is scanned now."""

    def scanned(self, path: Path, frames: tuple[Frame, ...]) -> None:
        """The file was scanned. Codes that are no frames are left out."""

    def failed(self, path: Path) -> None:
        """The file could not be scanned. The error is raised right after this."""

    def refused(self, path: Path) -> None:
        """The file has no codes, or one that is no frame, and was chosen on its own.

        An error is raised right after this. In a folder, such a file is passed over.
        """


@dataclass(frozen=True)
class _FrameTeller:
    """Tells a listener the frames of a file where the scan has payloads."""

    listener: ScanListener

    def started(self, path: Path) -> None:
        self.listener.started(path)

    def scanned(self, path: Path, payloads: Sequence[bytes]) -> None:
        self.listener.scanned(path, _valid_frames(payloads))

    def failed(self, path: Path) -> None:
        self.listener.failed(path)

    def refused(self, path: Path) -> None:
        self.listener.refused(path)


_SCAN_LISTENER: ContextVar[ScanListener | None] = ContextVar("scan_listener", default=None)


@contextmanager
def scan_listener(listener: ScanListener) -> Iterator[None]:
    """Tell ``listener`` of each file that is scanned while this is active."""

    token = _SCAN_LISTENER.set(listener)
    try:
        yield
    finally:
        _SCAN_LISTENER.reset(token)


_SCAN_STORE: ContextVar[ScanStore | None] = ContextVar("scan_store", default=None)


@contextmanager
def scan_store(store: ScanStore | None) -> Iterator[None]:
    """Take files from ``store`` while this is active, and keep there what is scanned.

    With None every file is scanned, also inside of another ``scan_store``.
    """

    token = _SCAN_STORE.set(store)
    try:
        yield
    finally:
        _SCAN_STORE.reset(token)


class NoQrFramesError(ValueError):
    """Raised when scan inputs contain no usable recovery frames."""

    pass


__all__ = [
    "FrameInputResult",
    "NoQrFramesError",
    "ScanListener",
    "auth_frames_from_fallback",
    "auth_frames_from_payloads",
    "parse_recovery_text",
    "frame_from_fallback",
    "frame_from_scanned_payload",
    "format_recovery_input_error",
    "format_shard_input_error",
    "frames_from_fallback",
    "frames_from_fallback_text",
    "frames_from_payload_text",
    "frames_from_payloads",
    "frames_from_scan",
    "recovery_frames_from_scan",
    "scan_listener",
    "scan_store",
    "shard_frames_from_scan",
]


def format_recovery_input_error(exc: Exception) -> str:
    """Format recovery input errors with actionable user hints."""

    message = str(exc)
    return _format_qr_input_error(
        message,
        bad_payload_hint=(
            "That doesn't look like a QR payload. Paste one payload per line, "
            "or switch to recovery text."
        ),
        no_qr_hint="No QR data found. Try a clearer scan or paste recovery text.",
        scan_failed_hint="Check the scan path and try again.",
        file_hint="Check the path and try again.",
        default_hint="Try scanning images or paste recovery text.",
    )


def format_shard_input_error(exc: Exception) -> str:
    """Format shard QR input errors with shard-specific actionable hints."""

    message = str(exc)
    lowered = message.lower()
    if "no valid shard data found" in lowered or "unable to parse shard recovery text" in lowered:
        return "No shard data found. Try scanning PDFs/images or provide shard recovery text."
    return _format_qr_input_error(
        message,
        bad_payload_hint=(
            "That doesn't look like a shard QR payload. Paste one payload per line, "
            "or switch to shard recovery text."
        ),
        no_qr_hint="No shard QR data found. Try a clearer scan or switch to shard recovery text.",
        scan_failed_hint="Check the scan path and try again.",
        file_hint="Check the path and try again.",
        default_hint="Try scanning shard images or provide shard recovery text.",
    )


def _append_hint(message: str, hint: str) -> str:
    if not hint:
        return message
    if message.endswith((".", "!", "?")):
        return f"{message} {hint}"
    return f"{message}. {hint}"


def _format_qr_input_error(
    message: str,
    *,
    bad_payload_hint: str,
    no_qr_hint: str | None = None,
    scan_failed_hint: str | None = None,
    file_hint: str | None = None,
    default_hint: str | None = None,
) -> str:
    lowered = message.lower()
    if (
        "invalid qr payload" in lowered
        or "bad magic" in lowered
        or "frame length mismatch" in lowered
        or "crc mismatch" in lowered
    ):
        return bad_payload_hint
    if "no qr payloads found" in lowered:
        return no_qr_hint or bad_payload_hint
    if "scan failed" in lowered and scan_failed_hint:
        return _append_hint(message, scan_failed_hint)
    if ("file not found" in lowered or "unable to read file" in lowered) and file_hint:
        return _append_hint(message, file_hint)
    if default_hint:
        return _append_hint(message, default_hint)
    return message


def _read_text_lines(path: str) -> list[str]:
    """Read recovery text input from a file or stdin with size limits."""

    normalized_path = expand_user_path(path) or path
    if normalized_path == "-":
        text = _read_stdin_text_with_limit()
    else:
        text = _read_text_file_with_limit(Path(normalized_path))
    return text.splitlines()


def _read_text_file_with_limit(file_path: Path) -> str:
    """Read a regular UTF-8 recovery text file without following symlinks."""

    try:
        initial_stat = file_path.lstat()
    except FileNotFoundError as exc:
        raise FileNotFoundError(errno.ENOENT, "file not found", str(file_path)) from exc
    except PermissionError as exc:
        raise PermissionError(f"unable to read file: {file_path}") from exc
    except OSError as exc:
        raise OSError(f"unable to read file: {file_path}") from exc
    _validate_recovery_text_file_stat(file_path, initial_stat)
    fd = -1
    try:
        fd = os.open(file_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        opened_stat = os.fstat(fd)
        _validate_recovery_text_file_stat(file_path, opened_stat)
        if (opened_stat.st_dev, opened_stat.st_ino) != (initial_stat.st_dev, initial_stat.st_ino):
            raise ValueError(f"recovery input file changed while opening: {file_path}")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = _read_file_bytes_with_limit(handle)
    except FileNotFoundError as exc:
        raise FileNotFoundError(errno.ENOENT, "file not found", str(file_path)) from exc
    except PermissionError as exc:
        raise PermissionError(f"unable to read file: {file_path}") from exc
    except OSError as exc:
        raise OSError(f"unable to read file: {file_path}") from exc
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"file is not UTF-8 text: {file_path}. "
            "If this is a PDF or image, scan it for QR payloads instead."
        ) from exc


def _validate_recovery_text_file_stat(file_path: Path, file_stat: os.stat_result) -> None:
    if stat_module.S_ISLNK(file_stat.st_mode):
        raise ValueError(f"recovery input file must not be a symlink: {file_path}")
    if not stat_module.S_ISREG(file_stat.st_mode):
        raise ValueError(f"recovery input file must be a regular file: {file_path}")
    if file_stat.st_size > MAX_RECOVERY_TEXT_BYTES:
        raise ValueError(
            "recovery input exceeds "
            f"MAX_RECOVERY_TEXT_BYTES ({MAX_RECOVERY_TEXT_BYTES}): {file_stat.st_size} bytes"
        )


def _read_file_bytes_with_limit(handle: BinaryIO) -> bytes:
    try:
        return read_bounded_bytes(handle, max_bytes=MAX_RECOVERY_TEXT_BYTES)
    except StreamSizeLimitError as exc:
        raise ValueError(
            "recovery input exceeds "
            f"MAX_RECOVERY_TEXT_BYTES ({MAX_RECOVERY_TEXT_BYTES}): {exc.bytes_read} bytes"
        ) from exc


def _read_stdin_text_with_limit() -> str:
    """Read UTF-8 stdin incrementally and stop once the recovery size limit is exceeded."""

    stream_buffer = getattr(sys.stdin, "buffer", None)
    if stream_buffer is not None:
        chunks: list[bytes] = []
        total_bytes = 0
        while True:
            chunk = stream_buffer.read(64 * 1024)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > MAX_RECOVERY_TEXT_BYTES:
                raise ValueError(
                    "recovery input exceeds "
                    f"MAX_RECOVERY_TEXT_BYTES ({MAX_RECOVERY_TEXT_BYTES}): {total_bytes} bytes"
                )
            chunks.append(chunk)
        try:
            return b"".join(chunks).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                "stdin is not UTF-8 text. If this is a PDF or image, "
                "scan it for QR payloads instead."
            ) from exc

    chunks_text: list[str] = []
    total_bytes = 0
    while True:
        chunk = sys.stdin.read(64 * 1024)
        if not chunk:
            break
        total_bytes += len(chunk.encode("utf-8"))
        if total_bytes > MAX_RECOVERY_TEXT_BYTES:
            raise ValueError(
                "recovery input exceeds "
                f"MAX_RECOVERY_TEXT_BYTES ({MAX_RECOVERY_TEXT_BYTES}): {total_bytes} bytes"
            )
        chunks_text.append(chunk)
    return "".join(chunks_text)


def frame_from_fallback(path: str) -> Frame:
    """Decode a single fallback file into one frame."""

    lines = _read_text_lines(path)
    if _contains_fallback_markers(lines):
        sections = _split_fallback_sections(lines)
        populated_sections = [
            (section_name, section_lines)
            for section_name, section_lines in sections.items()
            if section_lines
        ]
        if len(populated_sections) != 1:
            raise ValueError("expected exactly one marked fallback section in shard recovery text")
        section_name, section_lines = populated_sections[0]
        return _frame_from_fallback_lines(section_lines, label=section_name)
    return _frame_from_fallback_lines(lines, label="fallback")


def _parse_fallback_section(
    lines: list[str],
    section_key: str,
    *,
    allow_invalid: bool,
    notices: list[WorkflowNotice],
    missing_error: str,
) -> Frame | None:
    """Parse a specific section from fallback lines, returning None if invalid and allowed."""
    if not _contains_fallback_markers(lines):
        return _frame_from_fallback_lines(lines, label=section_key)

    sections = _split_fallback_sections(lines)
    section_lines = sections.get(section_key)

    if not section_lines:
        raise ValueError(missing_error)

    try:
        return _frame_from_fallback_lines(section_lines, label=section_key)
    except ValueError as exc:
        if allow_invalid:
            notices.append(
                WorkflowNotice(
                    code=issue_codes.FALLBACK_SECTION_INVALID,
                    message=f"invalid {section_key} fallback ignored: {exc}",
                    details={"section": section_key, "reason": str(exc)},
                )
            )
            return None
        raise


def _frames_from_fallback_lines(
    lines: list[str],
    *,
    allow_invalid_auth: bool,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Decode fallback lines into MAIN and optional AUTH frames."""

    if not _contains_fallback_markers(lines):
        return _result(
            [_frame_from_fallback_lines(lines, label="fallback")],
            [],
            notice_sink,
        )

    sections = _split_fallback_sections(lines)
    if not sections["main"]:
        raise ValueError("missing MAIN fallback section; include the MAIN section from recovery")

    frames: list[Frame] = [_frame_from_fallback_lines(sections["main"], label="main")]
    notices: list[WorkflowNotice] = []
    if sections["auth"]:
        try:
            frames.append(_frame_from_fallback_lines(sections["auth"], label="auth"))
        except ValueError as exc:
            if allow_invalid_auth:
                notices.append(
                    WorkflowNotice(
                        code=issue_codes.AUTH_FALLBACK_INVALID,
                        message=f"invalid auth fallback ignored: {exc}",
                        details={"reason": str(exc)},
                    )
                )
            else:
                raise
    return _result(frames, notices, notice_sink)


def frames_from_fallback(
    path: str,
    *,
    allow_invalid_auth: bool,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Read fallback text from a path and decode frames."""

    lines = _read_text_lines(path)
    return _frames_from_fallback_lines(
        lines,
        allow_invalid_auth=allow_invalid_auth,
        notice_sink=notice_sink,
    )


def frames_from_fallback_text(
    text: str,
    *,
    allow_invalid_auth: bool = False,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Decode pasted recovery text into MAIN and optional AUTH frames."""

    return _frames_from_fallback_lines(
        text.splitlines(),
        allow_invalid_auth=allow_invalid_auth,
        notice_sink=notice_sink,
    )


def _non_empty_lines(lines: list[str]) -> list[str]:
    """Return stripped non-empty lines."""

    return [line.strip() for line in lines if line.strip()]


def _all_lines_match_fallback_text(lines: list[str]) -> bool:
    """Return whether the text has fallback content and no invalid lines."""

    non_empty = _non_empty_lines(lines)
    if not non_empty:
        return False
    try:
        # Labels and icons copied onto their own lines leave nothing after filtering.
        return bool(_filter_fallback_lines(non_empty))
    except ValueError:
        return False


def parse_recovery_text(text: str) -> tuple[str, FrameInputResult]:
    """Detect the printed format and retain the frames decoded during detection."""
    lines = text.splitlines()
    if _contains_fallback_markers(lines):
        return "fallback_marked", _frames_from_fallback_lines(lines, allow_invalid_auth=False)
    try:
        frames = _frames_from_payload_lines(lines)
    except ValueError:
        pass
    else:
        return "payload", FrameInputResult(frames=tuple(frames))
    if _all_lines_match_fallback_text(lines):
        return "fallback", _frames_from_fallback_lines(lines, allow_invalid_auth=False)
    raise ValueError(
        "input is neither a valid QR payload list nor valid fallback text; "
        "provide one format per input"
    )


def _auth_frames_from_fallback_lines(
    lines: list[str],
    *,
    allow_invalid_auth: bool,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Decode only the AUTH fallback section from recovery text."""

    notices: list[WorkflowNotice] = []
    frame = _parse_fallback_section(
        lines,
        "auth",
        allow_invalid=allow_invalid_auth,
        notices=notices,
        missing_error=(
            "missing AUTH fallback section; include AUTH fallback text or provide AUTH payloads"
        ),
    )
    return _result([frame] if frame else [], notices, notice_sink)


def auth_frames_from_fallback(
    path: str,
    *,
    allow_invalid_auth: bool,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Read and decode AUTH fallback frames from a file."""

    lines = _read_text_lines(path)
    return _auth_frames_from_fallback_lines(
        lines,
        allow_invalid_auth=allow_invalid_auth,
        notice_sink=notice_sink,
    )


def _frame_from_fallback_lines(lines: list[str], *, label: str) -> Frame:
    """Decode one fallback frame from lines."""

    return _parse_fallback_frame(lines, label=label)


def _frames_from_payload_lines(
    lines: list[str],
    *,
    label: str = "QR payloads",
    source: str = "input",
) -> list[Frame]:
    """Decode one QR payload per non-empty line."""

    frames: list[Frame] = []
    for idx, line in enumerate(lines, start=1):
        payload_text = line.strip()
        if not payload_text:
            continue
        try:
            frames.append(_frame_from_payload_text(payload_text))
        except ValueError as exc:
            raise ValueError(f"invalid QR payload on line {idx}: {exc}") from exc
    if not frames:
        raise ValueError(f"no {label} found in {source}; check the payload data")
    return frames


def frames_from_payload_text(
    text: str,
    *,
    label: str = "QR payloads",
    source: str = "pasted input",
) -> FrameInputResult:
    """Decode pasted QR payload lines into a frame-input result."""

    frames = _frames_from_payload_lines(text.splitlines(), label=label, source=source)
    return FrameInputResult(frames=tuple(frames))


def frames_from_payloads(path: str, *, label: str = "QR payloads") -> list[Frame]:
    """Read and decode QR payload lines from a text file."""

    lines = _read_text_lines(path)
    return _frames_from_payload_lines(lines, label=label, source=path)


def auth_frames_from_payloads(path: str) -> list[Frame]:
    """Read and validate AUTH-only payload files."""

    frames = frames_from_payloads(path, label="auth QR payloads")
    for frame in frames:
        if frame.frame_type != FrameType.AUTH:
            raise ValueError("auth QR payloads file must contain AUTH payloads only")
    return frames


def _frames_from_shard_inputs(
    fallback_files: list[str],
    frame_files: list[str],
) -> list[Frame]:
    """Load shard frames from fallback files and payload files."""

    frames: list[Frame] = []
    for path in fallback_files:
        frames.append(frame_from_fallback(path))
    for path in frame_files:
        frames.extend(frames_from_payloads(path, label="shard QR payloads"))
    return frames


def frames_from_scan(
    paths: list[str],
) -> list[Frame]:
    """Scan PDFs/images for QR payloads and decode valid frames."""

    payloads = _scan_payloads(paths)
    frames: list[Frame] = []
    errors: list[str] = []
    explicit_sources: set[Path] = set()
    explicit_frames_by_source: dict[Path, list[Frame]] = {}
    explicit_errors_by_source: dict[Path, list[str]] = {}
    auxiliary_sources: set[Path] = set()
    for idx, payload in enumerate(payloads, start=1):
        source_path = payload.source_path
        if payload.source_is_explicit:
            explicit_sources.add(source_path)
        if _is_auxiliary_document_payload(payload.data):
            auxiliary_sources.add(source_path)
            continue
        try:
            frame = _frame_from_scanned_payload(payload.data)
        except ValueError as exc:
            errors.append(f"#{idx}: {exc}")
            if payload.source_is_explicit:
                explicit_errors_by_source.setdefault(source_path, []).append(str(exc))
            continue
        frames.append(frame)
        if payload.source_is_explicit:
            explicit_frames_by_source.setdefault(source_path, []).append(frame)
    _require_valid_explicit_scan_sources(
        explicit_sources=explicit_sources,
        frames_by_source=explicit_frames_by_source,
        errors_by_source=explicit_errors_by_source,
        auxiliary_sources=auxiliary_sources,
    )
    if not frames:
        # Companion documents are refused too when nothing else was given.
        _forget_scans(explicit_sources)
        if errors:
            detail = "; ".join(errors[:3])
            raise ValueError(f"invalid QR payloads ({len(errors)}): {detail}")
        raise NoQrFramesError("no QR payloads found; check the scan path and image quality")
    return frames


def _scan_payloads(paths: list[str]) -> list[ScannedQrPayload]:
    """Translate scanner failures into recovery input failures before decoding."""

    emit_phase(phase="scan", label="Scanning backup documents")

    def report(current: int) -> None:
        emit_progress(phase="scan", current=current, unit="documents")

    scan, listener, store = scan_qr_payloads_with_sources, _SCAN_LISTENER.get(), _SCAN_STORE.get()
    if listener is not None:
        scan = partial(scan, listener=_FrameTeller(listener))
    if store is not None:
        scan = partial(scan, store=store)
    try:
        payloads = scan(expand_user_paths(paths), on_progress=report)
    except NoQrPayloadsError as exc:
        raise NoQrFramesError(f"scan failed: {exc}") from exc
    except QrScanError as exc:
        raise ValueError(f"scan failed: {exc}") from exc
    if not payloads:
        raise NoQrFramesError("no QR payloads found; check the scan path and image quality")
    return payloads


def _valid_frames(payloads: Sequence[bytes]) -> tuple[Frame, ...]:
    frames = []
    for payload in payloads:
        try:
            frames.append(_frame_from_scanned_payload(payload))
        except ValueError:
            continue
    return tuple(frames)


def _require_valid_explicit_scan_sources(
    *,
    explicit_sources: set[Path],
    frames_by_source: dict[Path, list[Frame]],
    errors_by_source: dict[Path, list[str]],
    auxiliary_sources: set[Path],
) -> None:
    """Reject invalid explicit inputs while allowing companion-only QR documents."""

    for source_path in sorted(explicit_sources, key=str):
        frames = frames_by_source.get(source_path, [])
        errors = errors_by_source.get(source_path, [])
        useless = not frames and source_path not in auxiliary_sources
        if errors or useless:
            _tell_refused(source_path)
        if errors:
            details = _scan_payload_error_details(errors)
            raise ValueError(
                f"explicit scan input yielded invalid QR payloads: {source_path}{details}"
            )
        if useless:
            raise NoQrFramesError(f"explicit scan input yielded no valid QR frames: {source_path}")


def _tell_refused(source_path: Path) -> None:
    listener = _SCAN_LISTENER.get()
    if listener is not None:
        listener.refused(source_path)
    _forget_scans((source_path,))


def _forget_scans(source_paths: Iterable[Path]) -> None:
    store = _SCAN_STORE.get()
    if store is not None:
        for source_path in source_paths:
            store.forget(source_path)


def _is_auxiliary_document_payload(payload: bytes) -> bool:
    """Recognize companion QR content without using it to restore files or establish trust."""

    stripped = payload.lstrip()
    return (
        stripped.startswith(b"<!doctype html>")
        and b"<title>Ethernity Recovery Kit</title>" in stripped
    ) or stripped.startswith(b"<script>(globalThis._k||(globalThis._k=[])).push(")


def _scan_payload_error_details(errors: list[str]) -> str:
    if not errors:
        return ""
    preview = "; ".join(errors[:3])
    return f" ({len(errors)} invalid payload(s): {preview})"


def recovery_frames_from_scan(
    paths: list[str],
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Scan recovery input and keep only MAIN/AUTH frames."""

    frames = frames_from_scan(paths)
    recovery_frames = [
        frame for frame in frames if frame.frame_type in (FrameType.MAIN_DOCUMENT, FrameType.AUTH)
    ]
    ignored_shards = len(frames) - len(recovery_frames)
    if not recovery_frames:
        raise ValueError(
            "scan input did not contain recovery QR payloads; provide qr/recovery documents "
            "for recovery input and shard documents separately"
        )
    notices: list[WorkflowNotice] = []
    if ignored_shards:
        notices.append(
            WorkflowNotice(
                code=issue_codes.RECOVERY_SHARD_PAYLOADS_IGNORED,
                message=(
                    f"ignored {ignored_shards} shard QR payload(s) while reading recovery input; "
                    "provide shard documents separately"
                ),
                details={"ignored_frames": ignored_shards},
            )
        )
    return _result(recovery_frames, notices, notice_sink)


def shard_frames_from_scan(
    paths: list[str],
    *,
    notice_sink: WorkflowNoticeSink | None = None,
) -> FrameInputResult:
    """Scan shard input and keep only KEY_DOCUMENT frames."""

    frames = frames_from_scan(paths)
    shard_frames = [frame for frame in frames if frame.frame_type == FrameType.KEY_DOCUMENT]
    ignored_non_shards = len(frames) - len(shard_frames)
    if not shard_frames:
        raise ValueError(
            "scan input did not contain shard QR payloads; provide shard documents, "
            "shard payload files, or shard recovery text"
        )
    notices: list[WorkflowNotice] = []
    if ignored_non_shards:
        notices.append(
            WorkflowNotice(
                code=issue_codes.WARNING,
                message=(
                    f"ignored {ignored_non_shards} non-shard QR payload(s) "
                    "while reading shard input"
                ),
                details={"ignored_frames": ignored_non_shards},
            )
        )
    return _result(shard_frames, notices, notice_sink)


def _decode_payload(text: bytes | str) -> bytes:
    """Decode QR payload text with ASCII and size validation."""

    if isinstance(text, bytes):
        try:
            decoded_text = text.decode("ascii")
        except UnicodeDecodeError as exc:
            raise ValueError("QR payload text must be ASCII") from exc
    else:
        decoded_text = text
    cleaned = "".join(decoded_text.split())
    if len(cleaned) > MAX_QR_PAYLOAD_CHARS:
        raise ValueError(
            f"QR payload exceeds MAX_QR_PAYLOAD_CHARS ({MAX_QR_PAYLOAD_CHARS}): "
            f"{len(cleaned)} chars"
        )
    return decode_qr_payload(cleaned)


def _frame_from_payload_text(payload_text: bytes | str) -> Frame:
    """Decode a QR payload text/blob into a frame."""

    payload = _decode_payload(payload_text)
    return decode_frame(payload)


def _frame_from_scanned_payload(payload: bytes | str) -> Frame:
    """Decode one scanned QR payload (raw frame bytes first, then base64 text)."""

    if isinstance(payload, bytes):
        try:
            return decode_frame(payload)
        except ValueError:
            pass
    return _frame_from_payload_text(payload)


def frame_from_scanned_payload(payload: bytes | str) -> Frame:
    """Decode one scanner payload without exposing scanner codec internals."""

    return _frame_from_scanned_payload(payload)
