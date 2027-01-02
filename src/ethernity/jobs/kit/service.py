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

"""Validate, count, render, and publish the offline recovery kit."""

from __future__ import annotations

import ast
import ctypes
import errno
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, model_validator

from ethernity.config import AppConfig, apply_render_style, load_app_config
from ethernity.core.execution_control import cancellation_point
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.jobs.kit import printed
from ethernity.jobs.shared.documents import CreatedDocument
from ethernity.jobs.shared.events import (
    Phase,
    emit_finalizing,
    report,
    report_checked_page,
    report_render_page,
)
from ethernity.jobs.shared.file_summary import absolute_path
from ethernity.jobs.shared.issues import (
    JobIssue,
    JobValidationError,
)
from ethernity.jobs.shared.output_checks import check_save_folder, existing_output_warning
from ethernity.jobs.shared.page_layout import (
    KIT_RENDER_DOC_TYPES,
    ValidatedPaperSizeName,
    require_workflow_page_size,
)
from ethernity.page_sizes import DEFAULT_PAPER_SIZE_NAME
from ethernity.qr.capacity import fits_qr_payload
from ethernity.qr.codec import QrConfig
from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.service import RenderService
from ethernity.render.types import CodeLabel, DocumentOrigin, RenderInputs
from ethernity.render.validation import validate_rendered_pdf_document

DEFAULT_KIT_BUNDLE_NAME = "recovery_kit.bundle.html"
SCANNER_KIT_BUNDLE_NAME = "recovery_kit.scanner.bundle.html"
DEFAULT_KIT_OUTPUT = "recovery_kit_qr.pdf"
# Fill a version-30 alphanumeric symbol: at L, which the default setting prints the codes with, and
# at M. Codes with more correction get no larger than the second. Custom settings are probed below.
DEFAULT_KIT_CHUNK_SIZE = 2520
HIGHER_CORRECTION_CHUNK_SIZE = 1994
_MAX_QR_PROBE_BYTES = 4000
_JS_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_BASE91_ALPHABET = (
    "!#$%&'()*+,-./0123456789:;=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[]^_`abcdefghijklmnopqrstuvwxyz{|}~"
)
_DEV_KIT_DIST_ROOT = Path(__file__).resolve().parents[4] / "kit" / "dist"


KitVariant = Literal["lean", "scanner"]


def require_kit_layout(design: str, paper_size: str) -> None:
    require_workflow_page_size(design, paper_size, candidate_doc_types=KIT_RENDER_DOC_TYPES)


@dataclass(frozen=True, slots=True)
class KitCountKey:
    """Everything that decides how many pages a kit has."""

    variant: KitVariant
    design: str
    paper_size: str
    chunk_size: int | None
    config_path: Path | None


@dataclass(frozen=True, slots=True, kw_only=True)
class KitCount:
    """How many pages the kit of ``key`` has, or why nobody knows."""

    key: KitCountKey
    pages: int | None = None
    problem: JobIssue | None = None


KitFileLook = Literal["free", "taken", "folder", "unknown"]


@dataclass(frozen=True, slots=True, kw_only=True)
class KitPlace:
    """What was at the place of the PDF at one moment, and why it can't be saved there."""

    path: Path
    found: KitFileLook
    problem: JobIssue | None = None


class KitRequest(BaseModel):
    """A printable recovery kit and the files it is allowed to write."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid", hide_input_in_errors=True)

    output_path: Path = Path(DEFAULT_KIT_OUTPUT)
    config_path: Path | None = None
    variant: KitVariant = "lean"
    paper_size: ValidatedPaperSizeName = DEFAULT_PAPER_SIZE_NAME
    design: str = "sentinel"
    chunk_size: int | None = None
    save_html: bool = False
    may_replace: bool = False

    @model_validator(mode="after")
    def _validate_print_choices(self) -> KitRequest:
        require_kit_layout(self.design, self.paper_size)
        if self.chunk_size is not None and self.chunk_size <= 0:
            raise ValueError("QR sizing value must be positive")
        return self

    @property
    def destination(self) -> Path:
        """The whole path of the PDF."""

        return absolute_path(self.output_path)

    @property
    def html_path(self) -> Path | None:
        """Where the kit is saved as a web page, when that was asked for."""

        return self.output_path.with_suffix(".html") if self.save_html else None

    def comparable_values(self) -> dict[str, object]:
        """Return the fields so that the same file has the same value, however it was named."""

        return {**self.model_dump(), "output_path": self.destination}

    def count_key(self, variant: KitVariant | None = None) -> KitCountKey:
        """Name what decides the pages of this kit, or of the other kind of it."""

        return KitCountKey(
            variant or self.variant, self.design, self.paper_size, self.chunk_size, self.config_path
        )

    def output_warnings(self, issue: JobIssue | None) -> tuple[JobIssue, ...]:
        warnings = ()
        if issue is None:
            warnings = (
                *existing_output_warning(
                    self.output_path, code="KIT_OUTPUT_EXISTS", target="pdf_file"
                ),
                *existing_output_warning(
                    self.html_path, code="KIT_HTML_EXISTS", target="html_file"
                ),
            )
        if self.chunk_size is None:
            return warnings
        return (
            *warnings,
            JobIssue(
                code="KIT_CUSTOM_QR_SIZING",
                message="Custom sizing can change page count and make codes harder to scan.",
                severity="warning",
                section="qr",
            ),
        )


@dataclass(frozen=True)
class KitResult:
    output_path: Path
    chunk_count: int
    bytes_total: int
    pages: int | None
    html_path: Path | None = None

    @property
    def output_paths(self) -> tuple[Path, ...]:
        if self.html_path is None:
            return (self.output_path,)
        return self.output_path, self.html_path

    @property
    def documents(self) -> tuple[CreatedDocument, ...]:
        if self.pages is None:
            return ()
        return (CreatedDocument(path=self.output_path, kind="kit", pages=self.pages),)


@dataclass(frozen=True)
class KitBundleLoaderMetadata:
    payload: str
    compression: str
    alphabet: str = _BASE91_ALPHABET


def check_kit(request: KitRequest) -> JobIssue | None:
    if not request.output_path.name:
        return JobIssue(
            code="KIT_OUTPUT_REQUIRED",
            message="Choose a PDF file name.",
            section="output",
        )
    if request.output_path.is_dir():
        return JobIssue(
            code="KIT_OUTPUT_IS_DIRECTORY",
            message="Choose a PDF file, not a folder.",
            section="output",
        )
    if request.output_path.suffix.lower() != ".pdf":
        return JobIssue(
            code="KIT_OUTPUT_PDF_REQUIRED",
            message="Use a .pdf file name.",
            section="output",
        )
    parent = request.output_path.parent
    if parent.exists() and not parent.is_dir():
        return JobIssue(
            code="KIT_OUTPUT_PARENT_INVALID",
            message="The PDF's parent path is not a folder.",
            section="output",
        )
    if request.html_path is not None and request.html_path.is_dir():
        return JobIssue(
            code="KIT_HTML_IS_DIRECTORY",
            message=f"A folder is in the way of the HTML file: {request.html_path}",
            section="output",
        )
    return None


def look_at_kit_place(state: KitRequest) -> KitPlace:
    """Look at the disk to tell what is where the PDF goes. Call it from a worker."""

    path = state.destination
    found = _look_at_file(path)
    if found == "unknown":
        return KitPlace(path=path, found=found, problem=_PLACE_UNKNOWN)
    try:
        problem = check_kit(state) or check_save_folder(path.parent)
    except OSError:
        problem = _PLACE_UNKNOWN
    if problem is not None and problem.severity != "error":
        problem = None
    return KitPlace(path=path, found=found, problem=problem)


def _look_at_file(path: Path) -> KitFileLook:
    """``Path.exists`` can't tell: from Python 3.14 on it also says no when the disk refuses."""

    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "free"
    except (OSError, ValueError):
        return "unknown"
    is_folder = os.path.isdir(path) if stat.S_ISLNK(mode) else stat.S_ISDIR(mode)
    return "folder" if is_folder else "taken"


_FILE_APPEARED = JobIssue(
    code="KIT_FILE_APPEARED", message="There is now a file with this name.", section="output"
)
_PLACE_UNKNOWN = JobIssue(
    code="KIT_PLACE_UNKNOWN", message="this folder can't be opened", section="output"
)
_SETTINGS_UNUSABLE = JobIssue(
    code="SETTINGS_FILE_UNUSABLE", message="Your settings file can't be used", section="settings"
)
_CODES_TOO_LARGE = JobIssue(
    code="KIT_CODES_TOO_LARGE",
    message="This density doesn't work with your settings. Change it in More options.",
    section="qr",
)
_NOT_COUNTED = JobIssue(
    code="KIT_PAGES_NOT_COUNTED", message="The pages of this kit can't be counted", section="qr"
)


def count_kit(state: KitRequest, variant: KitVariant | None = None) -> KitCount:
    """Count the pages of a kit, or of the other kind of it, by laying it out without drawing it.

    This takes about a second the first time: call it from a worker, with a copy of the state.
    """

    key = state.count_key(variant)
    try:
        config = load_app_config(key.config_path, paper_size=key.paper_size)
    except (OSError, RuntimeError, ValueError):
        return KitCount(key=key, problem=_SETTINGS_UNUSABLE)
    try:
        cancellation_point()
        inputs, _ = _kit_inputs(
            key, apply_render_style(config, key.design), state.output_path, _preview_payloads
        )
        cancellation_point()
        return KitCount(key=key, pages=plan_document_summary(inputs).page_count)
    except ValueError:
        problem = _NOT_COUNTED if key.chunk_size is None else _CODES_TOO_LARGE
        return KitCount(key=key, problem=problem)
    except (OSError, RuntimeError):
        return KitCount(key=key, problem=_NOT_COUNTED)


def _require_permission(output_path: Path, html_path: Path | None, may_replace: bool) -> None:
    for path in (output_path, html_path):
        if path is None:
            continue
        found = _look_at_file(path)
        if found == "unknown":
            raise JobValidationError(_PLACE_UNKNOWN)
        if found == "folder":
            raise IsADirectoryError(path)
        if found == "taken" and not may_replace:
            raise JobValidationError(_FILE_APPEARED)


def create_kit(request: KitRequest) -> KitResult:
    """Check the request, render into staging, then publish the verified documents."""

    request = KitRequest.model_validate(request.model_dump(warnings=False), strict=True)
    issue = check_kit(request)
    if issue is not None:
        raise JobValidationError(issue)
    output_path, html_path = request.output_path, request.html_path
    may_replace = request.may_replace
    _require_permission(output_path, html_path, may_replace)
    config = load_app_config(request.config_path, paper_size=request.paper_size)
    config = apply_render_style(config, request.design)
    report(Phase.PREPARE)
    inputs, bundle_bytes = _kit_inputs(
        request.count_key(), config, output_path, build_kit_qr_payloads
    )
    report(Phase.OUTPUT)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ethernity-kit-", dir=output_path.parent) as staging:
        staged_path = Path(staging) / output_path.name
        inputs = replace(inputs, output_path=staged_path)
        report(Phase.RENDER)
        result = render_frames_to_pdf(inputs)
        report(Phase.VERIFY)
        validate_rendered_pdf_document(
            inputs=inputs, result=result, document_label="rendered recovery kit"
        )
        assert result.document_summary is not None
        staged_html = Path(staging) / "kit.html"
        if html_path is not None:
            staged_html.write_bytes(bundle_bytes)
        emit_finalizing()
        # A file can appear during rendering, verification or the final progress callback.
        _require_permission(output_path, html_path, may_replace)
        if html_path is None:
            _install(staged_path, output_path, may_replace)
        else:
            _publish_pair(
                staged_path, output_path, staged_html, html_path, bundle_bytes, may_replace
            )

    return KitResult(
        output_path=output_path,
        chunk_count=len(inputs.frames),
        bytes_total=len(bundle_bytes),
        pages=None if _look_at_file(output_path) == "free" else result.document_summary.page_count,
        html_path=html_path,
    )


def _rename_new(source: Path, destination: Path) -> bool:
    """Return False only when an exclusive rename is unavailable."""
    if os.name == "nt":
        source.rename(destination)
        return True

    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin":
        result = libc.renamex_np(old, new, 0x04)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        return False
    if result == 0:
        return True
    code = ctypes.get_errno()
    if code in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS):
        return False
    raise OSError(code, os.strerror(code), destination)


def _discard_if_ours(path: Path, installed: os.stat_result, expected: bytes | None = None) -> None:
    try:
        current = path.lstat()
        if not os.path.samestat(installed, current):
            return
        # FAT can reuse a deleted file's ID immediately. Check the web page too.
        if expected is not None and (
            current.st_size != len(expected) or path.read_bytes() != expected
        ):
            return
        path.unlink()
    except FileNotFoundError:
        pass


def _copy_new(source: Path, destination: Path) -> os.stat_result:
    # FAT32 and exFAT can refuse exclusive rename. Claim the name at open and
    # write only through that handle, never by replacing a reserved path.
    installed = None
    try:
        with source.open("rb") as reader, destination.open("xb") as writer:
            try:
                shutil.copyfileobj(reader, writer)
            finally:
                # Even a failed copy can have buffered data. FAT assigns the
                # final file ID only when the first block reaches the drive.
                try:
                    writer.flush()
                finally:
                    installed = os.fstat(writer.fileno())
    except BaseException:
        if installed is not None:
            _discard_if_ours(destination, installed)
        raise
    return installed


def _install(source: Path, destination: Path, may_replace: bool) -> os.stat_result:
    """Return the identity of the installed file for rollback of a PDF/HTML pair."""
    staged = source.stat()
    if may_replace:
        source.replace(destination)
        return staged
    try:
        if _rename_new(source, destination):
            return staged
        return _copy_new(source, destination)
    except FileExistsError as error:
        raise JobValidationError(_FILE_APPEARED) from error


def _publish_pair(
    pdf: Path, destination: Path, html: Path, web: Path, bundle: bytes, may_replace: bool
) -> None:
    """Keep the original web page recoverable until the PDF has been published."""
    installed = None
    # Outside the staging folder so even a failed rollback cannot discard the old file.
    previous = None
    if may_replace and _look_at_file(web) == "taken":
        previous = web.replace(web.with_name(f".ethernity-previous-{uuid4().hex}.html"))
    try:
        installed = _install(html, web, may_replace)
        _install(pdf, destination, may_replace)
    except BaseException:
        if previous is not None:
            previous.replace(web)
        elif installed is not None:
            _discard_if_ours(web, installed, bundle)
        raise
    if previous is not None:
        previous.unlink()


def _kit_inputs(
    key: KitCountKey,
    config: AppConfig,
    output_path: Path,
    build_payloads: Callable[[bytes, int, QrConfig], list[bytes]],
) -> tuple[RenderInputs, bytes]:
    """Build the same document for counting and for printing."""

    bundle_bytes = _load_kit_bundle(variant=key.variant)
    qr_config = config.qr_config
    data_config = printed.data_qr_config(qr_config)

    resolved_chunk_size = key.chunk_size
    if resolved_chunk_size is None:
        max_size = _max_qr_payload_bytes(b"A" * _MAX_QR_PROBE_BYTES, data_config)
        light = data_config.error.upper() == "L"
        full = DEFAULT_KIT_CHUNK_SIZE if light else HIGHER_CORRECTION_CHUNK_SIZE
        resolved_chunk_size = min(full, max_size)

    if resolved_chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    qr_payloads = build_payloads(
        bundle_bytes,
        resolved_chunk_size,
        data_config,
    )
    startup, data = qr_payloads[: printed.STARTUP_CODES], qr_payloads[printed.STARTUP_CODES :]
    doc_id = hashlib.blake2b(b"".join(qr_payloads), digest_size=DOC_ID_LEN).digest()
    # No spare can stand in for a startup code, so both are printed again after the others.
    qr_payloads = [*startup, *data, *startup]
    startup_configs = [printed.startup_qr_config(payload, qr_config) for payload in startup]
    qr_configs = [*startup_configs, *[data_config] * len(data), *startup_configs]
    frames = [
        Frame(
            version=VERSION,
            frame_type=FrameType.MAIN_DOCUMENT,
            doc_id=doc_id,
            index=index,
            total=len(qr_payloads),
            data=b"",
        )
        for index in range(len(qr_payloads))
    ]

    render_service = RenderService(config)
    inputs = render_service.kit_inputs(
        frames,
        output_path,
        qr_payloads=qr_payloads,
        context=render_service.base_context(),
        origin=DocumentOrigin(kind="recovery_kit"),
    )
    return replace(
        inputs,
        qr_configs=qr_configs,
        code_labels=_code_labels(len(startup), len(data)),
        on_page=report_render_page,
        on_checked_page=report_checked_page,
    ), bundle_bytes


def _code_labels(startup: int, numbered: int) -> list[CodeLabel]:
    """Name every code in the order it is printed in, with the numbers the start page uses."""

    last_part = startup + numbered - printed.spare_count(numbered)
    return [
        *(CodeLabel("START", number) for number in range(1, startup + 1)),
        *(
            CodeLabel("PART" if number <= last_part else "SPARE", number)
            for number in range(startup + 1, startup + numbered + 1)
        ),
        *(CodeLabel("START COPY", number) for number in range(1, startup + 1)),
    ]


def _normalize_kit_variant(value: str | None) -> str:
    variant = (value or "lean").strip().lower()
    if variant not in {"lean", "scanner"}:
        raise ValueError("variant must be 'lean' or 'scanner'")
    return variant


def _default_kit_bundle_name(variant: str) -> str:
    normalized = _normalize_kit_variant(variant)
    if normalized == "scanner":
        return SCANNER_KIT_BUNDLE_NAME
    return DEFAULT_KIT_BUNDLE_NAME


def _load_kit_bundle(*, variant: str = "lean") -> bytes:
    """Load the built-in recovery kit bundle from package or development build output."""

    bundle_name = _default_kit_bundle_name(variant)
    try:
        return files("ethernity.resources").joinpath("kit", bundle_name).read_bytes()
    except (FileNotFoundError, ModuleNotFoundError):
        pass
    candidate = _DEV_KIT_DIST_ROOT / bundle_name
    if candidate.exists():
        return candidate.read_bytes()
    raise FileNotFoundError(
        "Recovery kit bundle not found. Reinstall the package or rebuild the bundled kit assets."
    )


def _skip_js_string(source: str, offset: int) -> int:
    quote = source[offset]
    index = offset + 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return index


def _skip_js_space(source: str, offset: int) -> int:
    index = offset
    while index < len(source) and source[index].isspace():
        index += 1
    return index


def _extract_loader_string_literal(source: str, name: str) -> str | None:
    index = 0
    while index < len(source):
        char = source[index]
        if char in {'"', "'"}:
            index = _skip_js_string(source, index)
            continue
        if char == "/" and source[index : index + 2] == "//":
            newline = source.find("\n", index + 2)
            index = len(source) if newline < 0 else newline + 1
            continue
        if char == "/" and source[index : index + 2] == "/*":
            end = source.find("*/", index + 2)
            index = len(source) if end < 0 else end + 2
            continue
        match = _JS_IDENTIFIER_RE.match(source, index)
        if match is None:
            index += 1
            continue
        identifier = match.group(0)
        index = match.end()
        if identifier != name:
            continue
        assign_index = _skip_js_space(source, index)
        if assign_index >= len(source) or source[assign_index] != "=":
            continue
        value_index = _skip_js_space(source, assign_index + 1)
        if value_index < len(source) and source[value_index] in {'"', "'"}:
            return source[value_index : _skip_js_string(source, value_index)]
    return None


def _parse_loader_string_literal(literal: str, field: str) -> str:
    try:
        value = ast.literal_eval(literal)
    except (SyntaxError, ValueError) as exc:
        raise ValueError(
            f"unsupported recovery kit bundle format: {field} is not a string"
        ) from exc
    if not isinstance(value, str):
        raise ValueError(f"unsupported recovery kit bundle format: {field} is not a string")
    return value


def _extract_kit_bundle_loader_metadata(bundle_bytes: bytes) -> KitBundleLoaderMetadata:
    try:
        bundle_text = bundle_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("recovery kit bundle is not valid UTF-8 HTML") from exc
    payload_literal = _extract_loader_string_literal(bundle_text, "p")
    if payload_literal is None:
        raise ValueError(
            "unsupported recovery kit bundle format: embedded loader payload was not found"
        )
    payload = _parse_loader_string_literal(payload_literal, "loader payload")
    compression = "gzip"
    compression_literal = _extract_loader_string_literal(bundle_text, "f")
    if compression_literal is not None:
        compression = _parse_loader_string_literal(
            compression_literal, "loader compression"
        ).lower()
    if compression != "gzip":
        raise ValueError("unsupported recovery kit bundle format: loader compression must be gzip")
    alphabet_literal = _extract_loader_string_literal(bundle_text, "a")
    alphabet = (
        _parse_loader_string_literal(alphabet_literal, "loader alphabet")
        if alphabet_literal is not None
        else _BASE91_ALPHABET
    )
    if len(alphabet) != 91 or len(set(alphabet)) != 91:
        raise ValueError("unsupported recovery kit bundle format: invalid Base91 alphabet")
    return KitBundleLoaderMetadata(payload=payload, compression=compression, alphabet=alphabet)


def _decode_base91(payload: str, alphabet: str) -> bytes:
    digits = {char: index for index, char in enumerate(alphabet)}
    output = bytearray()
    buffer = bits = 0
    value = -1
    for char in payload:
        if char not in digits:
            raise ValueError("invalid Base91 character in recovery kit bundle")
        digit = digits[char]
        if value < 0:
            value = digit
            continue
        value += digit * 91
        buffer |= value << bits
        bits += 13 if value & 8191 > 88 else 14
        while bits > 7:
            output.append(buffer & 255)
            buffer >>= 8
            bits -= 8
        value = -1
    if value >= 0:
        output.append((buffer | value << bits) & 255)
    return bytes(output)


def build_kit_qr_payloads(
    bundle_bytes: bytes,
    chunk_size: int,
    config: QrConfig,
) -> list[bytes]:
    loader_metadata = _extract_kit_bundle_loader_metadata(bundle_bytes)
    compressed = _decode_base91(loader_metadata.payload, loader_metadata.alphabet)
    if not compressed:
        raise ValueError("recovery kit bundle payload is empty")
    return printed.build_payloads(compressed, loader_metadata.compression, chunk_size, config)


def _max_qr_payload_bytes(data: bytes, config: QrConfig) -> int:
    max_probe = max(1, min(len(data), _MAX_QR_PROBE_BYTES))
    if not fits_qr_payload(data[:1], config):
        raise ValueError("QR settings cannot encode any payload bytes")
    if fits_qr_payload(data[:max_probe], config):
        return max_probe
    lower = 1
    upper = max_probe
    while lower + 1 < upper:
        mid = (lower + upper) // 2
        if fits_qr_payload(data[:mid], config):
            lower = mid
        else:
            upper = mid
    return lower


# Reuse codes across page counts as designs and paper change. Always rebuild for publication.
_preview_payloads = lru_cache(maxsize=4)(build_kit_qr_payloads)

__all__ = [
    "DEFAULT_KIT_CHUNK_SIZE",
    "DEFAULT_KIT_OUTPUT",
    "HIGHER_CORRECTION_CHUNK_SIZE",
    "KitCount",
    "KitCountKey",
    "KitFileLook",
    "KitPlace",
    "KitRequest",
    "KitResult",
    "KitVariant",
    "check_kit",
    "count_kit",
    "create_kit",
    "look_at_kit_place",
    "require_kit_layout",
]
