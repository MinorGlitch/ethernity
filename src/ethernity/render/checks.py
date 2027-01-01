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

"""Construct and validate render summaries."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from pypdf import PdfReader

from ethernity.encoding.framing import Frame, encode_frame
from ethernity.render.errors import RenderValidationError
from ethernity.render.fallback_pdf_text import validate_fallback_text_in_pdf
from ethernity.render.types import (
    FallbackSummary,
    LayoutReport,
    RenderedDocumentSummary,
    RenderInputs,
)

__all__ = [
    "build_rendered_document_summary",
    "extract_pdf_text",
    "frame_digest",
    "qr_payload_digest",
    "validate_fallback_summary",
    "validate_fallback_text_in_pdf",
    "validate_layout_report",
    "validate_pdf_has_pages",
    "validate_rendered_document_summary",
    "validate_text_in_pdf",
]


def frame_digest(frame: Frame) -> str:
    """Return the stable digest used by render summaries for a frame."""

    return hashlib.sha256(encode_frame(frame)).hexdigest()


def qr_payload_digest(payload: bytes | str) -> str:
    """Return the stable digest used by render summaries for an encoded QR payload."""

    digest = hashlib.sha256()
    if isinstance(payload, str):
        digest.update(b"str\x00")
        digest.update(payload.encode("utf-8"))
    else:
        digest.update(b"bytes\x00")
        digest.update(bytes(payload))
    return digest.hexdigest()


def build_rendered_document_summary(
    inputs: RenderInputs,
    *,
    qr_payloads: Sequence[bytes | str] | None = None,
    encoded_payload_count: int,
    physical_qr_count: int,
    physical_qr_payload_indexes: Sequence[int] | None = None,
    page_count: int = 0,
    fallback_summary: FallbackSummary | None,
) -> RenderedDocumentSummary:
    """Build the app-wide summary record for one rendered PDF document."""

    planned_payloads = inputs.encoded_payloads() if qr_payloads is None else qr_payloads
    qr_payload_digests = tuple(qr_payload_digest(payload) for payload in planned_payloads)
    physical_indexes = tuple(physical_qr_payload_indexes or ())
    if physical_indexes:
        _validate_physical_qr_indexes(
            physical_indexes,
            expected_encoded_payload_count=len(qr_payload_digests),
        )
    physical_payload_digests = tuple(qr_payload_digests[index] for index in physical_indexes)

    return RenderedDocumentSummary(
        output_path=str(inputs.output_path),
        doc_type=inputs.doc_type,
        frame_digests=tuple(frame_digest(frame) for frame in inputs.frames),
        encoded_payload_count=encoded_payload_count,
        physical_qr_count=physical_qr_count,
        page_count=page_count,
        fallback_summary=fallback_summary,
        qr_payload_digests=qr_payload_digests,
        physical_qr_payload_indexes=physical_indexes,
        physical_qr_payload_digests=physical_payload_digests,
    )


def validate_pdf_has_pages(path: str | Path, *, document_label: str | None = None) -> PdfReader:
    """Load a rendered PDF and require it to contain at least one page."""

    document_path = Path(path)
    label = document_label or document_path.name
    try:
        reader = PdfReader(str(document_path))
    except Exception as exc:
        raise RenderValidationError(
            f"{label} is invalid: {exc}", details={"path": str(path)}
        ) from exc
    if len(reader.pages) <= 0:
        raise RenderValidationError(
            f"{label} must contain at least one page",
            details={"path": str(path)},
        )
    return reader


def validate_fallback_summary(
    *,
    document_label: str,
    frames: Sequence[Frame],
    fallback_summary: FallbackSummary | None,
) -> None:
    """Validate that fallback summary data matches the planned fallback frames."""

    if fallback_summary is None:
        raise RenderValidationError(f"{document_label} is missing fallback render summary")
    expected_digests = tuple(frame_digest(frame) for frame in frames)
    if fallback_summary.section_frame_digests != expected_digests:
        raise RenderValidationError(
            f"{document_label} fallback summary does not match the planned fallback frames"
        )
    if (
        fallback_summary.expected_section_count != len(frames)
        or fallback_summary.consumed_section_count != len(frames)
        or not fallback_summary.fully_consumed
        or fallback_summary.emitted_block_count <= 0
        or fallback_summary.emitted_line_count <= 0
        or fallback_summary.emitted_line_count != len(fallback_summary.emitted_fallback_lines)
    ):
        raise RenderValidationError(
            f"{document_label} did not emit all fallback recovery sections",
            details={
                "expected_section_count": len(frames),
                "recorded_expected_section_count": fallback_summary.expected_section_count,
                "consumed_section_count": fallback_summary.consumed_section_count,
                "emitted_block_count": fallback_summary.emitted_block_count,
                "emitted_line_count": fallback_summary.emitted_line_count,
                "emitted_fallback_line_count": len(fallback_summary.emitted_fallback_lines),
                "fully_consumed": fallback_summary.fully_consumed,
            },
        )


def validate_rendered_document_summary(
    *,
    document_label: str,
    inputs: RenderInputs,
    document_summary: RenderedDocumentSummary | None,
) -> None:
    """Validate that a document summary matches the render inputs that produced it."""

    if document_summary is None:
        raise RenderValidationError(f"{document_label} is missing rendered document summary")
    if Path(document_summary.output_path) != Path(inputs.output_path):
        raise RenderValidationError(
            f"{document_label} summary output path does not match render inputs",
            details={
                "expected_output_path": str(inputs.output_path),
                "recorded_output_path": document_summary.output_path,
            },
        )
    if document_summary.doc_type != inputs.doc_type:
        raise RenderValidationError(
            f"{document_label} summary doc_type does not match render inputs",
            details={
                "expected_doc_type": inputs.doc_type,
                "recorded_doc_type": document_summary.doc_type,
            },
        )
    expected_frame_digests = tuple(frame_digest(frame) for frame in inputs.frames)
    if document_summary.frame_digests != expected_frame_digests:
        raise RenderValidationError(
            f"{document_label} summary frame digests do not match render inputs",
            details={
                "expected_frame_count": len(expected_frame_digests),
                "recorded_frame_count": len(document_summary.frame_digests),
            },
        )
    expected_encoded_payload_count = len(inputs.qr_payloads or inputs.frames)
    if document_summary.encoded_payload_count != expected_encoded_payload_count:
        raise RenderValidationError(
            f"{document_label} summary encoded payload count does not match render inputs",
            details={
                "expected_encoded_payload_count": expected_encoded_payload_count,
                "recorded_encoded_payload_count": document_summary.encoded_payload_count,
            },
        )
    expected_qr_payload_digests = tuple(
        qr_payload_digest(payload) for payload in inputs.encoded_payloads()
    )
    recorded_qr_payload_digests = (
        document_summary.qr_payload_digests
        if document_summary.qr_payload_digests
        else expected_qr_payload_digests
    )
    if recorded_qr_payload_digests != expected_qr_payload_digests:
        raise RenderValidationError(
            f"{document_label} summary QR payload digests do not match render inputs",
            details={
                "expected_qr_payload_count": len(expected_qr_payload_digests),
                "recorded_qr_payload_count": len(recorded_qr_payload_digests),
            },
        )
    _validate_summary_qr_placements(
        inputs,
        document_summary,
        document_label,
        expected_encoded_payload_count,
        expected_qr_payload_digests,
    )


def _validate_summary_qr_placements(
    inputs: RenderInputs,
    document_summary: RenderedDocumentSummary,
    document_label: str,
    expected_encoded_payload_count: int,
    expected_qr_payload_digests: tuple[str, ...],
) -> None:
    if not inputs.render_qr and document_summary.physical_qr_count != 0:
        raise RenderValidationError(
            f"{document_label} summary physical QR count does not match render inputs",
            details={
                "expected_physical_qr_count": 0,
                "recorded_physical_qr_count": document_summary.physical_qr_count,
            },
        )
    if not inputs.render_qr and (
        document_summary.physical_qr_payload_indexes or document_summary.physical_qr_payload_digests
    ):
        raise RenderValidationError(
            f"{document_label} summary physical QR payloads do not match render inputs",
            details={
                "expected_physical_qr_count": 0,
                "recorded_physical_qr_payload_count": len(
                    document_summary.physical_qr_payload_digests
                ),
            },
        )
    if inputs.render_qr and document_summary.physical_qr_count < expected_encoded_payload_count:
        raise RenderValidationError(
            f"{document_label} summary physical QR count is below render inputs",
            details={
                "minimum_physical_qr_count": expected_encoded_payload_count,
                "recorded_physical_qr_count": document_summary.physical_qr_count,
            },
        )
    if inputs.render_qr:
        _validate_physical_qr_indexes(
            document_summary.physical_qr_payload_indexes,
            expected_encoded_payload_count=expected_encoded_payload_count,
        )
        expected_physical_digests = tuple(
            expected_qr_payload_digests[index]
            for index in document_summary.physical_qr_payload_indexes
        )
        if document_summary.physical_qr_payload_digests != expected_physical_digests:
            raise RenderValidationError(
                f"{document_label} summary physical QR payload digests do not match QR indexes",
                details={
                    "recorded_physical_qr_count": document_summary.physical_qr_count,
                    "recorded_physical_qr_payload_count": len(
                        document_summary.physical_qr_payload_digests
                    ),
                },
            )
        if (
            len(document_summary.physical_qr_payload_indexes) != document_summary.physical_qr_count
            or len(document_summary.physical_qr_payload_digests)
            != document_summary.physical_qr_count
        ):
            raise RenderValidationError(
                f"{document_label} summary physical QR payload count does not match placements",
                details={
                    "recorded_physical_qr_count": document_summary.physical_qr_count,
                    "recorded_physical_qr_index_count": len(
                        document_summary.physical_qr_payload_indexes
                    ),
                    "recorded_physical_qr_payload_count": len(
                        document_summary.physical_qr_payload_digests
                    ),
                },
            )
        if _first_physical_qr_occurrences(document_summary.physical_qr_payload_indexes) != tuple(
            range(expected_encoded_payload_count)
        ):
            raise RenderValidationError(
                f"{document_label} summary physical QR placements omit or reorder payloads",
                details={
                    "expected_payload_indexes": tuple(range(expected_encoded_payload_count)),
                    "recorded_first_payload_indexes": _first_physical_qr_occurrences(
                        document_summary.physical_qr_payload_indexes
                    ),
                },
            )


def validate_layout_report(
    *,
    document_label: str,
    layout_report: LayoutReport | None,
    expected_page_count: int,
) -> None:
    """Require complete, non-overflowing measured layout data for a rendered document."""

    if layout_report is None:
        raise RenderValidationError(f"{document_label} is missing render layout report")
    if (
        layout_report.page_count != expected_page_count
        or len(layout_report.pages) != expected_page_count
    ):
        raise RenderValidationError(
            f"{document_label} layout report page count does not match the PDF file",
            details={
                "expected_page_count": expected_page_count,
                "recorded_page_count": layout_report.page_count,
                "recorded_page_entry_count": len(layout_report.pages),
            },
        )
    expected_page_numbers = tuple(range(1, expected_page_count + 1))
    recorded_page_numbers = tuple(page.page_number for page in layout_report.pages)
    if recorded_page_numbers != expected_page_numbers:
        raise RenderValidationError(
            f"{document_label} layout report page order does not match the PDF file",
            details={
                "expected_page_numbers": expected_page_numbers,
                "recorded_page_numbers": recorded_page_numbers,
            },
        )
    if layout_report.overflow:
        overflow_components = tuple(
            component_id
            for page in layout_report.pages
            for component_id in (*page.overflow_component_ids, *page.out_of_bounds_component_ids)
        )
        raise RenderValidationError(
            f"{document_label} layout report reports clipped or out-of-bounds content",
            details={"overflow_component_ids": overflow_components[:10]},
        )


def _validate_physical_qr_indexes(
    indexes: Sequence[int],
    *,
    expected_encoded_payload_count: int,
) -> None:
    for index in indexes:
        if (
            isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or index >= expected_encoded_payload_count
        ):
            raise RenderValidationError(
                "render summary contains an invalid physical QR payload index",
                details={
                    "invalid_index": index,
                    "expected_encoded_payload_count": expected_encoded_payload_count,
                },
            )


def _first_physical_qr_occurrences(indexes: Sequence[int]) -> tuple[int, ...]:
    seen: set[int] = set()
    first_indexes: list[int] = []
    for index in indexes:
        if index in seen:
            continue
        seen.add(index)
        first_indexes.append(index)
    return tuple(first_indexes)


def validate_text_in_pdf(
    *,
    document_label: str,
    reader: PdfReader,
    expected_text: Sequence[str],
    whole_words: bool = False,
    details_key: str = "missing_text",
    missing_message: str | None = None,
) -> None:
    """Validate that expected text fragments are present in extracted PDF text."""

    extracted_text = extract_pdf_text(reader)
    if whole_words:
        # A hyphen is part of an identifier: SIGNING-SHARD-01 cannot supply SHARD-01.
        # Match complete phrases too, including inventory descriptions spanning several words.
        missing = []
        for value, count in Counter(expected_text).items():
            matches = re.findall(rf"(?<!\S){re.escape(value)}(?!\S)", extracted_text)
            missing.extend([value] * (count - len(matches)))
    else:
        missing = [value for value in expected_text if value and value not in extracted_text]
    if missing:
        message = (
            f"{missing_message}: {', '.join(missing[:3])}"
            if missing_message is not None
            else f"{document_label} is missing expected text: {', '.join(missing[:3])}"
        )
        raise RenderValidationError(
            message,
            details={details_key: missing[:3], f"{details_key}_count": len(missing)},
        )


def extract_pdf_text(reader: PdfReader) -> str:
    """Extract text from all pages in a PDF reader."""

    return "\n".join((page.extract_text() or "") for page in reader.pages)
