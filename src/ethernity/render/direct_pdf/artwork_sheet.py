"""One-page recovery sheets with measured fallback density and original artwork."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace

from ethernity.encoding.zbase32 import ZBASE32_ALPHABET
from ethernity.qr.codec import QrConfig
from ethernity.render.direct_pdf import document_inputs, fallback_layout
from ethernity.render.direct_pdf.artwork import (
    Artwork,
    color,
    document_values,
    expanded_elements,
    text_style,
)
from ethernity.render.direct_pdf.components import Line
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.text_measure import measured_grouped_line_length
from ethernity.render.template import LayoutElement, PageArtwork, SheetDensity, SheetFallback
from ethernity.render.types import FallbackSummary, RenderInputs

_MINIMUM_NUMBER_SIZE_PT = 6.5


@dataclass(frozen=True)
class _MeasuredSheet:
    """Readable fallback density, with column width in template coordinates."""

    density: SheetDensity
    sections: tuple[fallback_layout.FallbackSectionLines, ...]
    entries: tuple[fallback_layout.FallbackEntry, ...]
    column_width: float
    capacity: int


@dataclass(frozen=True)
class _SheetCard:
    """The fallback card and its rows, in template coordinates."""

    top: float
    height: float
    column_width: float
    rows: int
    stride: float
    title_extra: float


def sheet_document(
    painter: Artwork,
    inputs: RenderInputs,
    context: document_inputs.DocumentRenderContext,
    payload: bytes | str,
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    document = painter.definition.document(inputs.doc_type)
    spec = document.sheet
    if spec is None:
        raise ValueError("Recovery sheet requires a fallback layout")
    measured = _sheet_content(painter, inputs, spec)
    sections = measured.sections
    entries = measured.entries
    if not sections[0].title:
        entries = (fallback_layout.FallbackTitleEntry(0, "SHARD PAYLOAD"), *entries)
    card = _measure_card(painter, spec, measured, len(entries))
    values = document_values(context)
    values.update(
        page_number=1,
        page_count=1,
        doc_id_short=context.doc_id[:10],
        fallback_title=sections[0].title or "",
    )
    items = document_inputs.qr_payload_items((payload,), config=inputs.qr_config or QrConfig())
    art = _fit_qr(painter, document.first, spec.qr_bottom_gap, card.top)
    art = _center_qr(painter, art, spec.qr_area_top, card.top)
    plans = painter.paint_plans(art, values, prefix="p1", items=items)
    plans.extend(_card_plans(painter, spec, card, values))
    for index, entry in enumerate(entries):
        plans.extend(_entry_plans(painter, spec, measured.density, card, entry, index))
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
    return [plans], fallback_layout.build_fallback_summary(inputs, sections, (page,))


def _measure_card(
    painter: Artwork, spec: SheetFallback, measured: _MeasuredSheet, entry_count: int
) -> _SheetCard:
    _, sy = painter.scale
    _, y, _, height = spec.box
    density = measured.density
    stride = (density.row_height + density.row_gap) / sy
    title_extra = density.title_extra_height / sy
    rows = (
        math.ceil(entry_count / density.columns)
        if spec.balanced_columns
        else min(measured.capacity, entry_count)
    )
    top = y
    if spec.bottom_anchor:
        anchored_height = spec.top + rows * stride + title_extra + spec.bottom
        top = y + height - anchored_height
        height = anchored_height
    return _SheetCard(top, height, measured.column_width, rows, stride, title_extra)


def _card_plans(
    painter: Artwork, spec: SheetFallback, card: _SheetCard, values: Mapping[str, str | int]
) -> list[PaintPlan]:
    """Stretch the card artwork over the measured height, with any hatch above its first panel."""

    left, _, card_width, _ = spec.box
    placed = []
    for element in expanded_elements(painter.definition, spec.decoration):
        x, y, width, height = element.box
        if element.stretch_x:
            width = card_width
        if element.stretch_y:
            height = card.height
        placed.append(_sized(element, (x + left, y + card.top, width, height), None))
    plans = painter.paint_plans(PageArtwork(elements=tuple(placed)), values, prefix="p1-sheet")
    if spec.hatch:
        # Hatch underneath the border, headings and fallback text.
        plans[1:1] = _hatch_plans(painter, spec, card.top, card.height)
    return plans


def _entry_plans(
    painter: Artwork,
    spec: SheetFallback,
    density: SheetDensity,
    card: _SheetCard,
    entry: fallback_layout.FallbackEntry,
    index: int,
) -> list[PaintPlan]:
    """Place one title or payload line in its column at the chosen density."""

    values: dict[str, str | int]
    if isinstance(entry, fallback_layout.FallbackTitleEntry):
        values = {"title": entry.title}
        elements, size = spec.title, density.title_size
        text_height = density.title_height or density.row_height
    else:
        values = {"payload": entry.text, "number": entry.line_number}
        elements, size = spec.row, density.font_size
        text_height = density.row_height
    column, row = divmod(index, card.rows)
    left = spec.box[0] + column * (card.column_width + spec.column_gap)
    top = card.top + spec.top + row * card.stride + (card.title_extra if column or row else 0)
    placed = []
    for element in expanded_elements(painter.definition, elements):
        x, y, width, height = element.box
        if element.stretch_x:
            width = width + card.column_width - (spec.box[2] - 2 * spec.padding)
        if element.stretch_y:
            height = card.height
        font_size = element.font_size if element.keeps_shape else None
        if element.kind == "text" and not element.keeps_shape:
            height = min(height, text_height) / painter.scale[1]
            font_size = size
            if element.is_number:
                style = text_style(painter.definition, element.style or "")
                font_size = max(_MINIMUM_NUMBER_SIZE_PT, min(style.size_pt, size))
        placed.append(_sized(element, (x + left, y + top, width, height), font_size))
    return painter.paint_plans(
        PageArtwork(elements=tuple(placed)), values, prefix=f"p1-fallback-{index}"
    )


def _sized(
    element: LayoutElement, box: tuple[float, float, float, float], font_size: float | None
) -> LayoutElement:
    return element.with_box(box).model_copy(update={"font_size": font_size})


def _fit_qr(painter: Artwork, art: PageArtwork, gap: float | None, bottom: float) -> PageArtwork:
    """Keep a compact sheet's QR full-sized unless its fallback needs the space."""
    if gap is None:
        return art
    fitted = []
    for element in expanded_elements(painter.definition, art.elements):
        if element.qr_slot is not None:
            if element.kind != "image":
                raise ValueError("Sheet QR fitting requires an unframed QR image")
            x, y, width, height = element.box
            size = min(width, height, bottom - gap - y)
            if size <= 0:
                raise ValueError("Sheet QR image does not fit above the fallback card")
            element = element.with_box((x + width - size, y, size, size))
        fitted.append(element)
    return art.model_copy(update={"elements": tuple(fitted)})


def _center_qr(painter: Artwork, art: PageArtwork, top: float | None, bottom: float) -> PageArtwork:
    """Center the complete QR group above the measured fallback card."""
    if top is None:
        return art
    elements = expanded_elements(painter.definition, art.elements)
    qr = [element for element in elements if element.qr_slot is not None]
    if not qr:
        raise ValueError("Sheet QR centering requires a QR group")
    tops, bottoms = zip(*(element.vertical_extent for element in qr), strict=True)
    start, end = min(tops), max(bottoms)
    if end - start > bottom - top:
        raise ValueError("Sheet QR group does not fit above the fallback card")
    offset = (top + bottom - start - end) / 2
    centered = tuple(
        element.moved(0, offset) if element.qr_slot is not None else element for element in elements
    )
    return art.model_copy(update={"elements": centered})


def _sheet_content(painter: Artwork, inputs: RenderInputs, spec: SheetFallback) -> _MeasuredSheet:
    sx, sy = painter.scale
    area = spec.box
    for density in spec.profiles:
        column_width = (
            area[2] - 2 * spec.padding - (density.columns - 1) * spec.column_gap
        ) / density.columns
        font = replace(text_style(painter.definition, spec.body_style), size_pt=density.font_size)
        width = column_width * sx - spec.payload_inset
        if spec.numbering == "inline":
            width -= painter.surface.measure_text_width("99. ", font)
        payload_width = min(
            (
                element.box[2]
                + (column_width - (area[2] - 2 * spec.padding) if element.stretch_x else 0)
            )
            * sx
            for element in expanded_elements(painter.definition, spec.row)
            if element.has_payload
        )
        width = min(width, payload_width)
        length = measured_grouped_line_length(
            painter.surface,
            style=font,
            alphabet=ZBASE32_ALPHABET,
            group_size=4,
            max_width_mm=width,
            safety_mm=spec.safety,
        )
        sections = fallback_layout.fallback_sections(
            inputs.fallback_sections or (), group_size=4, line_length=length
        )
        entries = fallback_layout.fallback_entries(sections)
        stride = (density.row_height + density.row_gap) / sy
        capacity = math.floor(
            (area[3] - spec.top - spec.bottom - density.title_extra_height / sy) / stride
        )
        if capacity > 0 and len(entries) + int(not sections[0].title) <= capacity * density.columns:
            break
    else:
        raise ValueError("Recovery sheet fallback exceeds its readable one-page capacity")
    return _MeasuredSheet(density, sections, entries, column_width, capacity)


def _hatch_plans(
    painter: Artwork, spec: SheetFallback, top: float, height: float
) -> list[PaintPlan]:
    """Place hatch lines from template coordinates into physical page coordinates."""
    assert spec.hatch is not None
    sx, sy = painter.scale
    area = spec.box
    plans: list[PaintPlan] = []
    left = (area[0] + spec.hatch_inset) * sx
    right = (area[0] + area[2] - spec.hatch_inset) * sx
    ht = (height - 2 * spec.hatch_inset) * sy
    yt = (top + spec.hatch_inset) * sy
    offset = left - ht
    index = 0
    while offset <= right:
        x1 = max(left, offset)
        y1 = yt + max(0, left - offset)
        x2 = min(right, offset + ht)
        y2 = yt + ht - max(0, offset + ht - right)
        if y1 <= yt + ht and y2 >= yt and (x1 != x2 or y1 != y2):
            plans.append(
                Line(f"p1-sheet-hatch-{index}", color(spec.hatch), 0.12).plan(
                    painter.surface, start_x_mm=x1, start_y_mm=y1, end_x_mm=x2, end_y_mm=y2
                )
            )
        offset += spec.hatch_step
        index += 1
    return plans
