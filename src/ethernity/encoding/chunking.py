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

"""Chunk and reassemble framed payloads with bounds enforcement."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ethernity.core.bounds import MAX_CIPHERTEXT_BYTES, MAX_MAIN_FRAME_TOTAL
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, decode_frame
from ethernity.encoding.zbase32 import decode_fallback_lines as _decode_fallback_lines

# Matches qr.chunk_size in the shipped config.toml; a test compares the two.
DEFAULT_CHUNK_SIZE = 512


def chunk_payload(
    payload: bytes,
    *,
    doc_id: bytes,
    frame_type: int,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    version: int = VERSION,
) -> list[Frame]:
    """Split a payload into frames while enforcing frame-type constraints."""

    if not payload:
        raise ValueError("payload cannot be empty")
    if len(doc_id) != DOC_ID_LEN:
        raise ValueError(f"doc_id must be {DOC_ID_LEN} bytes")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    total = (len(payload) + chunk_size - 1) // chunk_size
    if int(frame_type) == int(FrameType.MAIN_DOCUMENT) and total > MAX_MAIN_FRAME_TOTAL:
        raise ValueError(
            f"MAIN_DOCUMENT total exceeds MAX_MAIN_FRAME_TOTAL ({MAX_MAIN_FRAME_TOTAL}): {total}"
        )
    if int(frame_type) == int(FrameType.AUTH) and total != 1:
        raise ValueError("AUTH payload must be a single-frame payload")
    if int(frame_type) == int(FrameType.KEY_DOCUMENT) and total != 1:
        raise ValueError("KEY_DOCUMENT payload must be a single-frame payload")
    base_size = len(payload) // total
    remainder = len(payload) % total

    frames: list[Frame] = []
    offset = 0
    for idx in range(total):
        size = base_size + (1 if idx < remainder else 0)
        start = offset
        end = start + size
        frames.append(
            Frame(
                version=version,
                frame_type=frame_type,
                doc_id=doc_id,
                index=idx,
                total=total,
                data=payload[start:end],
            )
        )
        offset = end
    return frames


def reassemble_payload(
    frames: Sequence[Frame],
    *,
    expected_doc_id: bytes | None = None,
    expected_frame_type: int | None = None,
) -> bytes:
    """Reassemble MAIN_DOCUMENT frames into a single payload with consistency checks."""

    if not frames:
        raise ValueError("no frames provided")

    if expected_doc_id is not None:
        doc_id = expected_doc_id
    else:
        doc_id = frames[0].doc_id
    frame_type = expected_frame_type if expected_frame_type is not None else frames[0].frame_type
    if int(frame_type) != int(FrameType.MAIN_DOCUMENT):
        raise ValueError("reassembly is only defined for MAIN_DOCUMENT frames")
    total = frames[0].total
    version = frames[0].version

    _validate_reassembly_header(doc_id, total)
    seen: dict[int, Frame] = {}
    for frame in frames:
        _validate_reassembly_frame(
            frame, doc_id=doc_id, frame_type=frame_type, total=total, version=version
        )
        if frame.index in seen:
            existing = seen[frame.index]
            if existing.data != frame.data:
                raise ValueError("conflicting duplicate frames detected")
            continue
        seen[frame.index] = frame

    if len(seen) != total:
        raise ValueError("missing frames")

    payload = b"".join(seen[idx].data for idx in range(total))
    if len(payload) > MAX_CIPHERTEXT_BYTES:
        raise ValueError(
            f"reassembled payload exceeds MAX_CIPHERTEXT_BYTES ({MAX_CIPHERTEXT_BYTES}): "
            f"{len(payload)} bytes"
        )
    return payload


def _validate_reassembly_header(doc_id: bytes, total: int) -> None:
    if len(doc_id) != DOC_ID_LEN:
        raise ValueError(f"doc_id must be {DOC_ID_LEN} bytes")
    if total <= 0:
        raise ValueError("total must be positive")


def _validate_reassembly_frame(
    frame: Frame, *, doc_id: bytes, frame_type: int, total: int, version: int
) -> None:
    if frame.doc_id != doc_id:
        raise ValueError("mismatched doc_id")
    if frame.frame_type != frame_type:
        raise ValueError("mismatched frame_type")
    if frame.total != total:
        raise ValueError("mismatched total")
    if frame.version != version:
        raise ValueError("mismatched version")
    if frame.index < 0:
        raise ValueError("index must be non-negative")
    if frame.index >= total:
        raise ValueError("index must be < total")


def fallback_lines_to_frame(lines: Iterable[str]) -> Frame:
    """Decode fallback text lines into a single frame."""

    data = _decode_fallback_lines(lines)
    return decode_frame(data)
