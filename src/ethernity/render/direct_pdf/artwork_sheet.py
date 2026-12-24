"""One-page recovery sheets: the densest readable fallback text that fits beside the QR code."""

from __future__ import annotations

from dataclasses import dataclass

from ethernity.encoding.zbase32 import ZBASE32_ALPHABET
from ethernity.qr.codec import QrConfig
from ethernity.render.direct_pdf import document_inputs, fallback_layout, flow
from ethernity.render.direct_pdf.artwork import Artwork, RowsPlace, document_values
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.text_measure import measured_grouped_line_length
from ethernity.render.fallback_text import fallback_section_title
from ethernity.render.template import SheetDensity, SheetFallback
from ethernity.render.types import FallbackSummary, RenderInputs

# The widest number a sheet prints before a line.
_WIDEST_NUMBER = 99


@dataclass(frozen=True)
class _MeasuredSheet:
    """The fallback text at the density that fits, as lines and as columns of rows."""

    sections: tuple[fallback_layout.FallbackSectionLines, ...]
    entries: tuple[fallback_layout.FallbackEntry, ...]
    columns: list[list[flow.Node]]
    count: int


def sheet_document(
    painter: Artwork,
    inputs: RenderInputs,
    context: document_inputs.DocumentRenderContext,
    payload: bytes | str,
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    document = painter.definition.document(inputs.doc_type)
    if document.sheet is None:
        raise ValueError("Recovery sheet requires a fallback layout")
    values = document_values(context)
    sections = inputs.fallback_sections or ()
    values.update(
        page_number=1,
        page_count=1,
        doc_id_short=context.doc_id[:10],
        fallback_title=fallback_section_title(sections[0].label) or "" if sections else "",
    )
    items = document_inputs.qr_payload_items((payload,), config=inputs.qr_config or QrConfig())
    place = painter.rows_place(document.first, values, prefix="p1", items=items)
    measured = _sheet_content(painter, inputs, document.sheet, place)
    rows = painter.columns_node(place, "p1-fallback", measured.columns, measured.count)
    plans = painter.paint_plans(document.first, values, prefix="p1", items=items, rows=(rows,))
    page = fallback_layout.FallbackPage(
        1,
        tuple(
            fallback_layout.FallbackPageEntry(
                entry,
                index,
                None
                if isinstance(entry, fallback_layout.FallbackTitleEntry)
                else entry.line_number,
            )
            for index, entry in enumerate(measured.entries)
        ),
    )
    return [plans], fallback_layout.build_fallback_summary(inputs, measured.sections, (page,))


def _sheet_content(
    painter: Artwork, inputs: RenderInputs, spec: SheetFallback, place: RowsPlace
) -> _MeasuredSheet:
    """Return the lines at the first density at which they fit the room of their stack."""
    for density in spec.profiles:
        gaps = (density.columns - 1) * place.column_gap_mm
        room = flow.Size((place.room.width_mm - gaps) / density.columns, place.room.height_mm)
        sections = fallback_layout.fallback_sections(
            inputs.fallback_sections or (),
            group_size=4,
            line_length=_line_length(painter, spec, place, density, room.width_mm),
        )
        entries = fallback_layout.fallback_entries(sections)
        titled = entries
        if not sections[0].title:
            titled = (fallback_layout.FallbackTitleEntry(0, "SHARD PAYLOAD"), *entries)
        rows = [_row(painter, place, density, entry, index) for index, entry in enumerate(titled)]
        columns = flow.in_columns(rows, density.columns, room, spec.balanced_columns)
        if columns:
            return _MeasuredSheet(sections, entries, columns, density.columns)
    raise ValueError(
        f"{place.key}: the fallback text does not fit its room of"
        f" {place.room.width_mm:.1f} x {place.room.height_mm:.1f} mm at any readable size"
    )


def _line_length(
    painter: Artwork, spec: SheetFallback, place: RowsPlace, density: SheetDensity, width_mm: float
) -> int:
    """Return how many characters of a line fit the text that prints them at this density."""
    values = {"payload": ZBASE32_ALPHABET[0], "number": _WIDEST_NUMBER}
    size = flow.Size(width_mm, density.row_height)
    room = painter.text_room(place, "row", "payload", values, size, density.font_size)
    return measured_grouped_line_length(
        painter.surface,
        style=room.style,
        alphabet=ZBASE32_ALPHABET,
        group_size=4,
        max_width_mm=room.width_mm - room.lead_mm,
        safety_mm=spec.safety,
    )


def _row(
    painter: Artwork,
    place: RowsPlace,
    density: SheetDensity,
    entry: fallback_layout.FallbackEntry,
    index: int,
) -> flow.Node:
    """Return one title or payload line as a row of the density's height, in printed mm."""
    values: dict[str, str | int]
    if isinstance(entry, fallback_layout.FallbackTitleEntry):
        values = {"title": entry.title}
        role, size = "title", density.title_size
        height = max(density.title_height or density.row_height, density.row_height)
    else:
        values = {"payload": entry.text, "number": entry.line_number}
        role, size, height = "row", density.font_size, density.row_height
    return painter.row_node(
        place,
        role,
        values,
        f"p1-fallback-{index}",
        text_size=size,
        height_mm=height,
        space_after_mm=density.row_gap,
    )
