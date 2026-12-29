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

"""Shared dataclasses for render inputs, layouts, and page-building state."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ethernity.encoding.framing import Frame, encode_frame
from ethernity.formats.extension_mode import UpdateMode
from ethernity.page_sizes import (
    DEFAULT_PAPER_SIZE_NAME,
    PaperSize,
    normalize_paper_size_name,
    registered_paper,
    resolve_paper_size,
)
from ethernity.render.doc_types import SHARD_DOC_TYPES

if TYPE_CHECKING:
    from ethernity.qr.codec import QrConfig
    from ethernity.render.recovery_meta import RecoveryMeta

POINT_TO_MM = 25.4 / 72.0
# How far painted content may sit from its measured place before validation rejects it.
PAINT_TOLERANCE_MM = 0.02


@dataclass(frozen=True)
class DocumentOrigin:
    """Render-time origin metadata for root, extension, rebuilt, replacement, and kit documents."""

    kind: Literal[
        "root_backup",
        "extension",
        "rebuilt_backup",
        "replacement_recovery",
        "recovery_kit",
    ]
    extension_index: int | None = None
    update_mode: UpdateMode = UpdateMode.INCREMENTAL
    root_doc_id: str | None = None


@dataclass(frozen=True)
class ShardPosition:
    """One shard's place in its set and the quorum that set needs."""

    index: int
    total: int
    threshold: int

    def __post_init__(self) -> None:
        if min(self.index, self.total, self.threshold) < 1:
            raise ValueError("shard index, total, and threshold must be at least 1")
        if self.threshold > self.total:
            raise ValueError("shard threshold cannot exceed shard total")


@dataclass(frozen=True)
class FallbackSection:
    """A labeled frame included in fallback text sections."""

    label: str | None
    frame: Frame


@dataclass(frozen=True)
class CodeLabel:
    """What is printed over one code of a recovery kit, such as SPARE 21."""

    word: str
    number: int


@dataclass(frozen=True)
class RenderInputs:
    """Inputs consumed by the render pipeline for a single output document."""

    frames: Sequence[Frame]
    output_path: str | Path
    context: dict[str, object]
    doc_type: str
    origin: DocumentOrigin
    design_name: str = "sentinel"
    qr_config: QrConfig | None = None
    qr_payloads: Sequence[bytes | str] | None = None
    # One per QR payload, for a document whose codes do not all use ``qr_config``.
    qr_configs: Sequence[QrConfig] | None = None
    # One per QR payload, for a document whose codes are not simply counted.
    code_labels: Sequence[CodeLabel] | None = None
    fallback_sections: Sequence[FallbackSection] | None = None
    render_qr: bool = True
    render_fallback: bool = True
    recovery_meta: RecoveryMeta | None = None
    shard: ShardPosition | None = None
    layout_debug_json_path: str | Path | None = None
    page_size: PaperSize | None = None
    on_page: Callable[[str, int, int], None] | None = None
    # Hears the document type, the number of a page that was read back from the finished PDF
    # without a fault, and how many pages there are.
    on_checked_page: Callable[[str, int, int], None] | None = None

    def __post_init__(self) -> None:
        if self.origin is None:
            raise ValueError("render origin is required")
        is_shard_document = self.doc_type.strip().lower() in SHARD_DOC_TYPES
        if is_shard_document and self.shard is None:
            raise ValueError("shard position is required for shard documents")
        if self.shard is not None and not is_shard_document:
            raise ValueError("shard position is only valid for shard documents")
        if self.render_fallback and not self.fallback_sections:
            raise ValueError("fallback_sections are required when render_fallback is enabled")
        if self.page_size is not None and not isinstance(self.page_size, PaperSize):
            raise TypeError("page_size must be a PaperSize")
        configured_name = self.context.get("paper_size")
        if self.page_size is None:
            raw_name = (
                configured_name
                if isinstance(configured_name, str) and configured_name.strip()
                else DEFAULT_PAPER_SIZE_NAME
            )
            resolved_page_size = resolve_paper_size(raw_name)
        else:
            resolved_page_size = registered_paper(self.page_size)
        object.__setattr__(self, "page_size", resolved_page_size)
        if (
            isinstance(configured_name, str)
            and configured_name.strip()
            and normalize_paper_size_name(configured_name) != resolved_page_size.name
        ):
            raise ValueError(
                "typed page_size conflicts with context paper_size: "
                f"{resolved_page_size.name!r} != {configured_name!r}"
            )
        normalized_context = dict(self.context)
        normalized_context["paper_size"] = resolved_page_size.name
        object.__setattr__(self, "context", normalized_context)

    @property
    def paper(self) -> PaperSize:
        """The registered paper that the document is printed on, given or named in the context."""

        assert self.page_size is not None
        return self.page_size

    def encoded_payloads(self) -> tuple[bytes | str, ...]:
        """Return the given QR payloads, or the encoded frames when none were given."""

        if self.qr_payloads is not None:
            return tuple(self.qr_payloads)
        return tuple(encode_frame(frame) for frame in self.frames)


@dataclass(frozen=True)
class FallbackSummary:
    """Counts and exact fallback text consumed during page assembly."""

    section_frame_digests: tuple[str, ...]
    section_titles: tuple[str, ...]
    expected_section_count: int
    emitted_block_count: int
    emitted_line_count: int
    consumed_section_count: int
    fully_consumed: bool
    emitted_fallback_lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderedDocumentSummary:
    """Expected frames, QR placements, and fallback text for one rendered document."""

    output_path: str
    doc_type: str
    frame_digests: tuple[str, ...]
    encoded_payload_count: int
    physical_qr_count: int
    page_count: int = 0
    fallback_summary: FallbackSummary | None = None
    qr_payload_digests: tuple[str, ...] = ()
    physical_qr_payload_indexes: tuple[int, ...] = ()
    physical_qr_payload_digests: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenderRect:
    """A measured rectangle in millimeters."""

    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float

    @property
    def right_mm(self) -> float:
        return self.x_mm + self.width_mm

    @property
    def bottom_mm(self) -> float:
        return self.y_mm + self.height_mm


@dataclass(frozen=True)
class RenderTextMetadata:
    """Meaning of a printed recovery value, independent of its label and design."""

    role: Literal["recovery_passphrase", "recovery_quorum", "recovery_signing_public_key"]
    print_mode: str | None = None
    continuation_index: int = 0
    value_prefix: str = ""

    def __post_init__(self) -> None:
        if self.role not in {
            "recovery_passphrase",
            "recovery_quorum",
            "recovery_signing_public_key",
        }:
            raise ValueError("unsupported printed recovery value role")
        if self.continuation_index < 0:
            raise ValueError("recovery continuation index must be non-negative")


@dataclass(frozen=True)
class RenderTextLine:
    """Exact text and baseline expected from one planned paint operation."""

    text: str
    x_mm: float
    baseline_y_mm: float
    color: tuple[int, int, int]
    font_size_pt: float
    angle_deg: float = 0


@dataclass(frozen=True)
class ComponentLayout:
    """Measured placement, text, and overflow status for one component."""

    component_id: str
    rect: RenderRect
    used_rect: RenderRect | None = None
    overflow: bool = False
    component_type: str | None = None
    policy: str | None = None
    line_count: int | None = None
    overflow_line_count: int | None = None
    font_size_pt: float | None = None
    text_lines: tuple[RenderTextLine, ...] = ()
    text_metadata: RenderTextMetadata | None = None
    ink_regions: tuple[RenderRect, ...] | None = None

    @property
    def value_label(self) -> str:
        """Name the printed value in validation errors."""

        return self.text_metadata.role.replace("_", " ") if self.text_metadata else "planned text"


@dataclass(frozen=True)
class SeparationCheck:
    """Serializable result of one direct-layout separation check."""

    constraint_id: str
    first_region_id: str
    second_region_id: str
    minimum_clearance_mm: float
    measured_clearance_mm: float
    checked_pair_count: int
    satisfied: bool


@dataclass(frozen=True)
class PageLayout:
    """Measured components and spacing checks for one PDF page."""

    page_number: int
    rect: RenderRect
    component_ids: tuple[str, ...]
    overflow_component_ids: tuple[str, ...]
    out_of_bounds_component_ids: tuple[str, ...]
    components: tuple[ComponentLayout, ...]
    separation_constraints: tuple[SeparationCheck, ...] = ()

    @property
    def overflow(self) -> bool:
        return bool(self.overflow_component_ids or self.out_of_bounds_component_ids)

    def painted_text_lines(self) -> tuple[tuple[ComponentLayout, RenderTextLine], ...]:
        """Return every line that puts glyphs on the page, in paint order."""

        return tuple(
            (component, line)
            for component in self.components
            for line in component.text_lines
            if line.text
        )


@dataclass(frozen=True)
class LayoutReport:
    """Measured page geometry for one render operation."""

    backend: str
    page_count: int
    pages: tuple[PageLayout, ...]

    @property
    def overflow(self) -> bool:
        return any(page.overflow for page in self.pages)


@dataclass(frozen=True)
class RenderResult:
    """Document summaries and measured layouts used to validate the emitted PDF."""

    fallback_summary: FallbackSummary | None = None
    document_summary: RenderedDocumentSummary | None = None
    layout_report: LayoutReport | None = None
