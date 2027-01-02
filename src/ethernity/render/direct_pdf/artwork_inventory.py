"""Inventory documents: one row of the page's stack for each component, cut into pages."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial

from ethernity.render.direct_pdf import flow
from ethernity.render.direct_pdf.artwork import Artwork, RowsPlace, document_values
from ethernity.render.direct_pdf.document_inputs import DocumentRenderContext, non_negative_int
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.types import RenderInputs


@dataclass(frozen=True)
class _InventoryRow:
    identifier: str
    detail: str
    status: str = "Generated"

    @property
    def values(self) -> dict[str, str | int]:
        return {"identifier": self.identifier, "detail": self.detail, "status": self.status}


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


def inventory_document(
    painter: Artwork, inputs: RenderInputs, context: DocumentRenderContext
) -> list[list[PaintPlan]]:
    document = painter.definition.document(inputs.doc_type)
    sources = _inventory_rows(inputs)
    values = document_values(context)
    values.update(
        kit_qr_page_count=non_negative_int(inputs.context.get("kit_qr_page_count"), default=0),
        kit_qr_chunk_count=non_negative_int(inputs.context.get("kit_qr_chunk_count"), default=0),
    )
    # The stack that takes the rows has a box, so its room is the same whatever a page prints.
    places = [painter.rows_place(document.page(number), values, prefix="p") for number in (1, 2)]

    def place(page: int) -> RowsPlace:
        return places[min(page, 1)]

    def row(source: _InventoryRow, page: int, position: int) -> flow.Node:
        key = f"p{page + 1}-inventory-{position}"
        return painter.row_node(place(page), "row", source.values, key)

    cut = flow.break_rows(
        flow.ListRows([partial(row, source) for source in sources]),
        lambda page: place(page).room,
        "inventory",
    )
    values["page_count"] = len(cut)
    pages = []
    for page, shown in enumerate(cut):
        shown.extend(_empty_rows(painter, place(page), shown, f"p{page + 1}-inventory"))
        pages.append(
            painter.paint_plans(
                document.page(page + 1),
                {**values, "page_number": page + 1},
                prefix=f"p{page + 1}",
                rows=shown,
            )
        )
    return pages


def stand_in_rows(
    painter: Artwork, place: RowsPlace, prefix: str, count: int | None
) -> list[flow.Node]:
    """Return rows without the words of a component, at most as many as the page holds."""
    prefix = f"{prefix}-inventory"
    values = _InventoryRow("-", "-").values
    height = flow.row_height(painter.row_node(place, "row", values, prefix), place.room.width_mm)
    if height <= 0:
        raise ValueError(f"{prefix}: a row of an inventory needs a height")
    most = flow.spare_rows((), place.room, height)
    rows = [
        painter.row_node(place, "row", values, f"{prefix}-{index}")
        for index in range(most if count is None else min(count, most))
    ]
    return [*rows, *_empty_rows(painter, place, rows, prefix)]


def _empty_rows(
    painter: Artwork, place: RowsPlace, rows: Sequence[flow.Node], prefix: str
) -> list[flow.Node]:
    """Return an empty row for each one the room still has after the rows, if it draws them."""
    assert place.element.stack is not None
    if "empty" not in place.element.stack.rows:
        return []
    empty = painter.row_node(place, "empty", {}, f"{prefix}-empty")
    height = flow.row_height(empty, place.room.width_mm)
    if height <= 0:
        raise ValueError(f"{prefix}-empty: an empty row needs a height")
    count = flow.spare_rows(rows, place.room, height)
    return [
        painter.row_node(place, "empty", {}, f"{prefix}-empty-{len(rows) + index}")
        for index in range(count)
    ]
