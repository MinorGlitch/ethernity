"""Measured inventory rows in the template's writable table."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ethernity.render.direct_pdf.artwork import (
    Artwork,
    bound_text,
    document_values,
    place_elements,
    text_style,
)
from ethernity.render.direct_pdf.document_inputs import DocumentRenderContext, non_negative_int
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.text_fit import fit_text_to_width
from ethernity.render.direct_pdf.text_runs import RunsBox
from ethernity.render.template import InventoryArtwork, LayoutElement, PageArtwork
from ethernity.render.types import RenderInputs


@dataclass(frozen=True)
class _InventoryRow:
    identifier: str
    detail: str
    status: str = "Generated"


@dataclass(frozen=True)
class _MeasuredRow:
    """Row artwork and vertical extent in template coordinates."""

    elements: tuple[LayoutElement, ...]
    height: float


@dataclass(frozen=True)
class _PlacedRow:
    source: _InventoryRow
    layout: _MeasuredRow
    offset_y: float


def _inventory_rows(inputs: RenderInputs) -> tuple[_InventoryRow, ...]:
    raw = inputs.context.get("inventory_rows")
    rows: list[_InventoryRow] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if not isinstance(item, Mapping):
                raise ValueError("inventory rows must be objects")
            identifier = str(item.get("component_id") or "").strip()
            if not identifier:
                raise ValueError("inventory row requires a component_id")
            rows.append(
                _InventoryRow(
                    identifier,
                    str(item.get("detail") or ""),
                    str(item.get("status") or "Generated"),
                )
            )
        if rows:
            return tuple(rows)
    page_count = non_negative_int(inputs.context.get("kit_qr_page_count"), default=0)
    chunk_count = non_negative_int(inputs.context.get("kit_qr_chunk_count"), default=0)
    if not page_count:
        return (_InventoryRow("KIT-PAGE-01", "No QR chunks"),)
    chunks_per_page = max(1, math.ceil(chunk_count / page_count))
    return tuple(
        _InventoryRow(
            f"KIT-PAGE-{index + 1:02d}",
            f"KIT {index * chunks_per_page + 1:02d} to "
            f"KIT {min(chunk_count, (index + 1) * chunks_per_page):02d}"
            if chunk_count
            else f"KIT PAGE {index + 1:02d}",
        )
        for index in range(page_count)
    )


def _measure_row(painter: Artwork, spec: InventoryArtwork, row: _InventoryRow) -> _MeasuredRow:
    values: dict[str, str | int] = {
        "identifier": row.identifier,
        "detail": row.detail,
        "status": row.status,
    }
    sx, sy = painter.scale
    height = spec.row_height
    elements = []
    for element in spec.row:
        x, y, width, box_height = element.box
        if element.kind == "text" and element.fit == "wrap" and not element.keeps_shape:
            text_height = _wrapped_height(painter, element, values, width * sx)
            measured = max(box_height, text_height / sy)
            height = max(height, spec.row_height + measured - box_height)
            element = element.with_box((x, y, width, measured))
        elements.append(element)
    measured_elements = tuple(
        e.with_box((*e.box[:3], height)) if e.kind == "panel" and e.box[3] == spec.row_height else e
        for e in elements
    )
    return _MeasuredRow(measured_elements, height)


def _wrapped_height(
    painter: Artwork, element: LayoutElement, values: Mapping[str, str | int], width_mm: float
) -> float:
    if element.runs:
        runs = painter.styled_runs(element.key, element, values)
        box = RunsBox(element.key, runs, line_height_multiplier=element.line_height)
        return box.height_mm(painter.surface, width_mm)
    return fit_text_to_width(
        painter.surface,
        bound_text(element.key, element.text, values),
        text_style(painter.definition, element.style or ""),
        max_width_mm=width_mm,
        line_height_multiplier=element.line_height,
    ).height_mm


def inventory_document(
    painter: Artwork, inputs: RenderInputs, context: DocumentRenderContext
) -> list[list[PaintPlan]]:
    document = painter.definition.document(inputs.doc_type)
    rows = _inventory_rows(inputs)
    batches: list[tuple[PageArtwork, list[_PlacedRow]]] = []
    cursor = 0
    while cursor < len(rows):
        page = document.page(len(batches) + 1)
        spec = page.inventory
        if spec is None:
            raise ValueError("Inventory page requires a row layout")
        available = spec.row_height * spec.capacity
        batch: list[_PlacedRow] = []
        height = 0.0
        while cursor < len(rows):
            measured = _measure_row(painter, spec, rows[cursor])
            row_height = measured.height
            if row_height > available:
                raise ValueError("inventory row cannot fit on a page")
            if height + row_height > available + 1e-6:
                break
            batch.append(_PlacedRow(rows[cursor], measured, height))
            height += row_height
            cursor += 1
        batches.append((page, batch))
    values = document_values(context)
    values.update(
        page_count=len(batches),
        kit_qr_page_count=non_negative_int(inputs.context.get("kit_qr_page_count"), default=0),
        kit_qr_chunk_count=non_negative_int(inputs.context.get("kit_qr_chunk_count"), default=0),
    )
    pages = []
    for number, (page, batch) in enumerate(batches, 1):
        plans = painter.paint_plans(page, {**values, "page_number": number}, prefix=f"p{number}")
        assert page.inventory is not None
        for index, placed in enumerate(batch):
            row = placed.source
            plans.extend(
                place_elements(
                    painter,
                    placed.layout.elements,
                    {"identifier": row.identifier, "detail": row.detail, "status": row.status},
                    0,
                    page.inventory.top + placed.offset_y,
                    f"p{number}-inventory-{index}",
                )
            )
        pages.append(plans)
    return pages
