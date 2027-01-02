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

"""Decode the fallback text printed in a PDF and compare it with the expected frames."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence, Set

from pypdf import PdfReader

from ethernity.core.bounds import (
    MAX_FALLBACK_LINES,
    MAX_FALLBACK_NORMALIZED_CHARS,
    MAX_RECOVERY_TEXT_BYTES,
)
from ethernity.encoding.chunking import fallback_lines_to_frame
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.encoding.zbase32 import ZBASE32_ALPHABET, encode_zbase32
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import FallbackSection, FallbackSummary

_NUMBERED_FALLBACK_PREFIX = re.compile(r"(?<!\d)\d{1,5}\.\s*")
_ZBASE32_CHARS = frozenset(ZBASE32_ALPHABET)
_UNNUMBERED_FALLBACK_ANCHORS = frozenset(
    {
        "manual transcription",
        "scan in offline kit",
        "shard payload",
    }
)
_KNOWN_FALLBACK_TITLES = frozenset(
    {"auth frame", "key frame", "main frame", "shard frame", "shard payload"}
)
_MAX_EXTRACTED_PDF_LINES = MAX_FALLBACK_LINES * 4
_PDF_TEXT_LINE_BREAKS = frozenset(
    {"\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"}
)


def validate_fallback_text_in_pdf(
    *,
    document_label: str,
    reader: PdfReader,
    fallback_sections: Sequence[FallbackSection],
    fallback_summary: FallbackSummary | None = None,
) -> None:
    """Decode extracted fallback text and require exact, ordered frame equality."""

    sections = tuple(fallback_sections)
    if not sections:
        raise RenderValidationError(f"{document_label} has no expected fallback sections")
    _validate_fallback_recorded_titles(
        document_label=document_label,
        sections=sections,
        fallback_summary=fallback_summary,
    )
    extracted_lines = _bounded_extracted_pdf_lines(reader, document_label=document_label)
    regions = _fallback_section_regions(
        extracted_lines,
        sections=sections,
        document_label=document_label,
    )
    actual_frames: list[Frame] = []
    for index, (section, region) in enumerate(zip(sections, regions, strict=True)):
        expected_encoded_length = len(encode_zbase32(encode_frame(section.frame)))
        encoded = _extract_numbered_fallback_payload(
            region,
            expected_encoded_length=expected_encoded_length,
        )
        actual_frame = _try_decode_fallback_frame(encoded)
        if actual_frame is not None and _has_designated_unnumbered_payload(region):
            raise RenderValidationError(
                f"{document_label} fallback section {index + 1} contains an extra payload region",
                details={"section_index": index, "section_label": section.label},
            )
        if actual_frame is None:
            encoded = _extract_unnumbered_fallback_payload(
                region,
                document_label=document_label,
                section_index=index,
                section_label=section.label,
            )
            actual_frame = _try_decode_fallback_frame(encoded)
        if actual_frame is None:
            raise RenderValidationError(
                f"{document_label} fallback section {index + 1} is malformed or incomplete",
                details={"section_index": index, "section_label": section.label},
            )
        actual_frames.append(actual_frame)

    for index, (section, actual_frame) in enumerate(zip(sections, actual_frames, strict=True)):
        expected_frame = section.frame
        if actual_frame.frame_type != expected_frame.frame_type:
            reason = "frame role"
        elif actual_frame.doc_id != expected_frame.doc_id:
            reason = "document identity"
        elif encode_frame(actual_frame) != encode_frame(expected_frame):
            reason = "exact frame bytes"
        else:
            continue
        raise RenderValidationError(
            f"{document_label} fallback section {index + 1} does not match its expected {reason}",
            details={
                "section_index": index,
                "section_label": section.label,
                "expected_frame_type": int(expected_frame.frame_type),
                "actual_frame_type": int(actual_frame.frame_type),
                "expected_doc_id": expected_frame.doc_id.hex(),
                "actual_doc_id": actual_frame.doc_id.hex(),
            },
        )


def _validate_fallback_recorded_titles(
    *,
    document_label: str,
    sections: Sequence[FallbackSection],
    fallback_summary: FallbackSummary | None,
) -> None:
    if fallback_summary is None:
        return
    expected_titles = tuple(
        section.label.strip() for section in sections if section.label and section.label.strip()
    )
    if tuple(fallback_summary.section_titles) != expected_titles:
        raise RenderValidationError(
            f"{document_label} fallback summary section labels do not match render inputs",
            details={
                "expected_section_titles": expected_titles,
                "recorded_section_titles": fallback_summary.section_titles,
            },
        )


def _bounded_extracted_pdf_lines(reader: PdfReader, *, document_label: str) -> tuple[str, ...]:
    extracted_parts: list[str] = []
    extracted_bytes = 0
    extracted_line_count = 0
    for page in reader.pages:
        page_text = _extract_fallback_page_text(page)
        page_bytes = len(page_text.encode("utf-8"))
        extracted_bytes += page_bytes
        if extracted_bytes > MAX_RECOVERY_TEXT_BYTES:
            raise RenderValidationError(
                f"{document_label} extracted text exceeds MAX_RECOVERY_TEXT_BYTES "
                f"({MAX_RECOVERY_TEXT_BYTES})",
                details={"extracted_text_bytes": extracted_bytes},
            )
        extracted_line_count += _conservative_split_line_count(page_text)
        if extracted_line_count > _MAX_EXTRACTED_PDF_LINES:
            raise RenderValidationError(
                f"{document_label} extracted text exceeds the operational PDF line limit "
                f"({_MAX_EXTRACTED_PDF_LINES})",
                details={"extracted_line_count": extracted_line_count},
            )
        page_lines = page_text.splitlines()
        extracted_parts.extend(page_lines)
    return tuple(extracted_parts)


def _extract_fallback_page_text(page) -> str:
    """Exclude explicitly marked recovery values from structural fallback parsing."""

    marked: list[bool] = []
    extracted: list[str] = []

    def visit_operand(operator, operands, _matrix, _text_matrix) -> None:
        if operator in {b"BMC", b"BDC"}:
            marked.append(
                str(operands[0])
                in {"/recovery_passphrase", "/recovery_quorum", "/recovery_signing_public_key"}
            )
        elif operator == b"EMC" and marked:
            marked.pop()

    def visit_text(text, _matrix, _text_matrix, _font, _size) -> None:
        if not any(marked):
            extracted.append(text)

    page.extract_text(visitor_operand_before=visit_operand, visitor_text=visit_text)
    return "".join(extracted)


def _conservative_split_line_count(value: str) -> int:
    """Bound splitlines allocation without charging metadata against fallback-line limits."""

    if not value:
        return 0
    line_count = 1
    index = 0
    while index < len(value):
        char = value[index]
        if char in _PDF_TEXT_LINE_BREAKS:
            line_count += 1
            if char == "\r" and index + 1 < len(value) and value[index + 1] == "\n":
                index += 1
        index += 1
    return line_count


def _fallback_section_regions(
    lines: Sequence[str],
    *,
    sections: Sequence[FallbackSection],
    document_label: str,
) -> tuple[tuple[str, ...], ...]:
    labels = tuple(section.label.strip() if section.label else None for section in sections)
    normalized_lines = tuple(_normalize_section_title(line) for line in lines)
    if not any(labels):
        if len(sections) != 1:
            raise RenderValidationError(
                f"{document_label} has multiple unlabeled fallback sections",
            )
        _reject_unexpected_titles(normalized_lines, {"shard payload"}, document_label)
        return (tuple(lines),)
    if any(label is None for label in labels):
        raise RenderValidationError(
            f"{document_label} mixes labeled and unlabeled fallback sections"
        )

    expected_normalized_labels = {_normalize_section_title(label) for label in labels if label}
    _reject_unexpected_titles(normalized_lines, expected_normalized_labels, document_label)
    positions: list[int] = []
    final_positions: list[int] = []
    section_label_groups: list[tuple[tuple[int, ...], ...]] = []
    for label in labels:
        assert label is not None
        normalized_label = _normalize_section_title(label)
        matches = [index for index, line in enumerate(normalized_lines) if line == normalized_label]
        match_groups = _consecutive_index_groups(matches)
        if not match_groups:
            raise RenderValidationError(
                f"{document_label} is missing the {label!r} fallback section label",
                details={"section_label": label, "label_occurrences": 0},
            )
        if normalized_label in {"auth frame", "main frame"} and len(match_groups) != 1:
            raise RenderValidationError(
                f"{document_label} contains a duplicate {label!r} fallback section label",
                details={"section_label": label, "label_group_count": len(match_groups)},
            )
        positions.append(match_groups[0][-1])
        final_positions.append(match_groups[-1][-1])
        section_label_groups.append(match_groups)
    if positions != sorted(positions) or any(
        final_positions[index] >= positions[index + 1] for index in range(len(positions) - 1)
    ):
        raise RenderValidationError(
            f"{document_label} fallback section labels are reordered",
            details={"section_positions": tuple(positions)},
        )
    _validate_fallback_continuations(lines, labels, positions, section_label_groups, document_label)
    return tuple(
        tuple(lines[start + 1 : positions[index + 1] if index + 1 < len(positions) else None])
        for index, start in enumerate(positions)
    )


def _reject_unexpected_titles(
    normalized_lines: Sequence[str], expected: Set[str], document_label: str
) -> None:
    unexpected = sorted((_KNOWN_FALLBACK_TITLES - expected).intersection(normalized_lines))
    if unexpected:
        raise RenderValidationError(
            f"{document_label} contains unexpected fallback section labels",
            details={"unexpected_section_titles": tuple(unexpected)},
        )


def _validate_fallback_continuations(
    lines: Sequence[str],
    labels: Sequence[str | None],
    positions: Sequence[int],
    section_label_groups: Sequence[tuple[tuple[int, ...], ...]],
    document_label: str,
) -> None:
    for section_index, match_groups in enumerate(section_label_groups):
        next_section_start = (
            positions[section_index + 1] if section_index + 1 < len(positions) else len(lines)
        )
        for group_index, group in enumerate(match_groups):
            region_end = (
                match_groups[group_index + 1][0]
                if group_index + 1 < len(match_groups)
                else next_section_start
            )
            continuation_region = lines[group[-1] + 1 : region_end]
            if not _region_contains_fallback_payload(continuation_region):
                label = labels[section_index]
                raise RenderValidationError(
                    f"{document_label} contains an empty or duplicate {label!r} "
                    "fallback section label",
                    details={"section_label": label, "label_group_index": group_index},
                )


def _normalize_section_title(value: str) -> str:
    if not value.isascii():
        return ""
    normalized = " ".join(value.casefold().split())
    return normalized.strip("=-: ")


def _consecutive_index_groups(indexes: Sequence[int]) -> tuple[tuple[int, ...], ...]:
    groups: list[list[int]] = []
    for index in indexes:
        if not groups or index != groups[-1][-1] + 1:
            groups.append([index])
        else:
            groups[-1].append(index)
    return tuple(tuple(group) for group in groups)


def _extract_numbered_fallback_payload(
    lines: Sequence[str],
    *,
    expected_encoded_length: int | None = None,
) -> str | None:
    numbered: list[str] = []
    encoded_length = 0
    complete = False
    for line in lines:
        line_has_payload = False
        for payload in _numbered_line_payloads(line):
            line_has_payload = True
            if complete:
                return ""
            if len(numbered) >= MAX_FALLBACK_LINES:
                return ""
            numbered.append(payload)
            encoded_length += len(payload)
            if expected_encoded_length is not None and encoded_length > expected_encoded_length:
                return ""
            complete = encoded_length == expected_encoded_length
        if complete and not line_has_payload and line.strip():
            break
    if not numbered:
        return None
    encoded = "".join(numbered)
    if len(encoded) > MAX_FALLBACK_NORMALIZED_CHARS:
        return ""
    return encoded


def _region_contains_fallback_payload(lines: Sequence[str]) -> bool:
    if _extract_numbered_fallback_payload(lines) is not None:
        return True
    if _first_payload_run(lines):
        return True
    return _has_designated_unnumbered_payload(lines)


def _try_decode_fallback_frame(encoded: str | None) -> Frame | None:
    if not encoded:
        return None
    try:
        return fallback_lines_to_frame((encoded,))
    except ValueError:
        return None


def _extract_unnumbered_fallback_payload(
    lines: Sequence[str],
    *,
    document_label: str,
    section_index: int,
    section_label: str | None,
) -> str:
    normalized_section_label = (
        _normalize_section_title(section_label) if section_label is not None else None
    )
    anchor_indexes = [
        index
        for index, line in enumerate(lines)
        if _normalize_visual_heading(line) in _UNNUMBERED_FALLBACK_ANCHORS
        or (
            normalized_section_label is not None
            and _normalize_section_title(line) == normalized_section_label
        )
    ]
    payload_runs: list[tuple[str, ...]] = []
    if section_label is not None:
        initial_run = _first_payload_run(lines)
        if initial_run:
            payload_runs.append(initial_run)
    if anchor_indexes:
        for anchor_index in anchor_indexes:
            run = _consecutive_payload_lines(lines, start=anchor_index + 1)
            if run:
                payload_runs.append(run)
    if not payload_runs:
        raise RenderValidationError(
            f"{document_label} fallback section {section_index + 1} has no designated "
            "extractable payload region",
            details={"section_index": section_index},
        )
    candidate_stream = "".join(payload for run in payload_runs for payload in run)
    payload_line_count = sum(len(run) for run in payload_runs)
    if payload_line_count > MAX_FALLBACK_LINES:
        raise RenderValidationError(
            f"{document_label} fallback section {section_index + 1} exceeds "
            f"MAX_FALLBACK_LINES ({MAX_FALLBACK_LINES})",
        )
    if len(candidate_stream) > MAX_FALLBACK_NORMALIZED_CHARS:
        raise RenderValidationError(
            f"{document_label} fallback section {section_index + 1} exceeds "
            f"MAX_FALLBACK_NORMALIZED_CHARS ({MAX_FALLBACK_NORMALIZED_CHARS})",
        )
    return candidate_stream


def _strip_trailing_marks(value: str) -> str:
    """Drop spaces and the invisible or private-use characters that follow extracted text."""

    stripped = value.strip()
    while stripped and unicodedata.category(stripped[-1]) in {"Cf", "Co"}:
        stripped = stripped[:-1].rstrip()
    return stripped


def _normalize_visual_heading(value: str) -> str:
    stripped = value.strip()
    while stripped and unicodedata.category(stripped[0]) in {"Cf", "Co"}:
        stripped = stripped[1:].lstrip()
    stripped = _strip_trailing_marks(stripped)
    if not stripped.isascii():
        return ""
    return " ".join(stripped.casefold().split())


def _has_designated_unnumbered_payload(lines: Sequence[str]) -> bool:
    for index, line in enumerate(lines):
        if _normalize_visual_heading(line) not in _UNNUMBERED_FALLBACK_ANCHORS:
            continue
        if _consecutive_payload_lines(lines, start=index + 1):
            return True
    return False


def _consecutive_payload_lines(lines: Sequence[str], *, start: int) -> tuple[str, ...]:
    payloads: list[str] = []
    for line in lines[start:]:
        payload = _normalize_extracted_unnumbered_payload(line)
        if payload is None:
            break
        payloads.append(payload)
    return tuple(payloads)


def _first_payload_run(lines: Sequence[str]) -> tuple[str, ...]:
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if _normalize_extracted_unnumbered_payload(line) is not None:
            return _consecutive_payload_lines(lines, start=index)
        return ()
    return ()


def _normalize_extracted_unnumbered_payload(value: str) -> str | None:
    stripped = _strip_trailing_marks(value)
    if not stripped:
        return None
    tokens = stripped.replace("-", " ").split()
    if not tokens or any(len(token) != 4 for token in tokens[:-1]):
        return None
    if not 1 <= len(tokens[-1]) <= 4:
        return None
    if any(
        not char.isascii() or char.lower() not in _ZBASE32_CHARS
        for token in tokens
        for char in token
    ):
        return None
    return "".join(token.lower() for token in tokens)


def _normalize_extracted_payload(value: str) -> str | None:
    stripped = _strip_trailing_marks(value)
    if not stripped:
        return None
    normalized: list[str] = []
    for char in stripped:
        if char.isspace() or char == "-":
            continue
        if not char.isascii():
            return None
        lowered = char.lower()
        if lowered not in _ZBASE32_CHARS:
            return None
        normalized.append(lowered)
    return "".join(normalized) or None


def _numbered_line_payloads(line: str) -> tuple[str, ...]:
    matches = tuple(_NUMBERED_FALLBACK_PREFIX.finditer(line))
    payloads: list[str] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
        payload = _normalize_extracted_payload(line[match.end() : end])
        if payload is not None:
            payloads.append(payload)
    return tuple(payloads)
