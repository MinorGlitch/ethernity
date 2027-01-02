"""One-page recovery sheets: the largest readable fallback text that fits beside the QR code."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ethernity.qr.codec import QrConfig
from ethernity.render.direct_pdf import document_inputs, fallback_layout, flow
from ethernity.render.direct_pdf.artwork import Artwork, RowsPlace, document_values
from ethernity.render.direct_pdf.fallback_rows import (
    GROUP_SIZE,
    LineRows,
    NoRoomForLine,
    StandInLines,
)
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.fallback_text import fallback_section_title
from ethernity.render.types import FallbackSummary, RenderInputs

_UNTITLED = "SHARD PAYLOAD"


@dataclass(frozen=True)
class _MeasuredSheet:
    """The fallback text at the size that fits, as lines and as columns of rows."""

    rows: LineRows
    entries: tuple[fallback_layout.FallbackEntry, ...]
    columns: list[list[flow.Node]]


def sheet_document(
    painter: Artwork,
    inputs: RenderInputs,
    context: document_inputs.DocumentRenderContext,
    payload: bytes | str,
    *,
    where: str,
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    """Return the page of a sheet; ``where`` names it when its text is refused."""
    document = painter.definition.document(inputs.doc_type)
    values = document_values(context)
    sections = inputs.fallback_sections or ()
    values.update(
        page_number=1,
        page_count=1,
        doc_id_short=context.doc_id[:10],
        fallback_title=fallback_section_title(sections[0].label) or "" if sections else "",
    )
    items = document_inputs.qr_payload_items((payload,), configs=(inputs.qr_config or QrConfig(),))
    place = painter.rows_place(document.first, values, prefix="p1", items=items)
    stack = place.element.stack
    if stack is None or stack.lines is None:
        raise ValueError(f"{place.key}: a sheet prints its text in a stack with lines")
    text = fallback_layout.fallback_text(sections, group_size=GROUP_SIZE)
    measured = _sheet_content(painter, text, place, values, where)
    rows: list[flow.Node] = []
    head = measured.rows.head("p1-fallback-head")
    if head is not None:
        rows.append(head)
    rows.append(measured.rows.in_columns("p1-fallback", measured.columns))
    plans = painter.paint_plans(document.first, values, prefix="p1", items=items, rows=rows)
    printed = (_printed(measured.entries),)
    printed_sections = fallback_layout.printed_sections(text, printed)
    return [plans], fallback_layout.build_fallback_summary(inputs, printed_sections, printed)


def stand_in_rows(
    painter: Artwork,
    place: RowsPlace,
    values: Mapping[str, str | int],
    prefix: str,
    lines: int | None,
    *,
    where: str,
) -> StandInLines:
    """Return rows that take the room of a title and this many lines, as a sheet prints them.

    They have the first size at which all of them fit. Without a count the sheet is full at
    the first size at which a line holds a group.
    """
    stack = place.element.stack
    assert stack is not None and stack.lines is not None
    key = f"{prefix}-stand-in"
    for size in stack.lines.sizes:
        rows = LineRows(painter, place, size, values=values)
        try:
            rows.line_length()
        except NoRoomForLine:
            continue
        title = rows.title(key, _UNTITLED)
        line = rows.blank(key, height_mm=rows.row_height_mm + size.row_gap)
        count = lines
        if count is None:
            count = (1 + flow.spare_rows((title,), rows.room, _height(line))) * rows.columns - 1
        room = flow.Size(rows.cell_width_mm, rows.room.height_mm)
        built = [title, *[line] * count]
        columns = flow.in_columns(built, rows.columns, room, rows.layout.balanced_columns)
        if columns:
            heights = [[_height(row) for row in column] for column in columns]
            return StandInLines.of(rows, key, heights, _height(line))
    raise ValueError(f"{where}: {place.key}: a sheet has no room for {lines} fallback lines")


def _height(row: flow.Node) -> float:
    height = row.sizing.height
    assert isinstance(height, (int, float))
    return height


def _sheet_content(
    painter: Artwork,
    text: fallback_layout.FallbackCursor,
    place: RowsPlace,
    values: dict[str, str | int],
    where: str,
) -> _MeasuredSheet:
    """Return the lines at the first size at which all of them fit the room of their stack."""
    stack = place.element.stack
    assert stack is not None and stack.lines is not None
    refusal: NoRoomForLine | None = None
    for size in stack.lines.sizes:
        try:
            measured = _at_size(LineRows(painter, place, size, values=values), text)
        except NoRoomForLine as exc:
            refusal = exc
            continue
        if measured is not None:
            return measured
        refusal = None
    if refusal is not None:
        raise ValueError(f"{where}: {place.key}: {refusal}") from refusal
    raise ValueError(
        f"{where}: {place.key}: the fallback text does not fit its room of"
        f" {place.room.width_mm:.1f} x {place.room.height_mm:.1f} mm at any readable size"
    )


def _at_size(rows: LineRows, text: fallback_layout.FallbackCursor) -> _MeasuredSheet | None:
    """Return the text cut into lines and columns at one size, or nothing if it does not fit.

    A longer last number makes shorter lines, so the text is cut until its numbers hold.
    """

    def cut(
        longest: Mapping[int, int],
    ) -> tuple[LineRows, tuple[fallback_layout.FallbackEntry, ...]]:
        sized = rows.with_numbers_to(longest.get(0, 0))
        return sized, text.rest(sized.line_length())

    rows, entries = fallback_layout.cut_until_numbers_fit(cut, lambda made: (_printed(made[1]),))
    titled = entries
    if not isinstance(entries[0], fallback_layout.FallbackTitleEntry):
        titled = (fallback_layout.FallbackTitleEntry(0, _UNTITLED), *entries)
    built = [_row(rows, entry, index) for index, entry in enumerate(titled)]
    room = flow.Size(rows.cell_width_mm, rows.room.height_mm)
    columns = flow.in_columns(built, rows.columns, room, rows.layout.balanced_columns)
    return _MeasuredSheet(rows, entries, columns) if columns else None


def _printed(entries: Sequence[fallback_layout.FallbackEntry]) -> fallback_layout.FallbackPage:
    """Return what the one page of a sheet prints, for the check that none of it is lost."""
    return fallback_layout.FallbackPage(
        1,
        tuple(
            fallback_layout.FallbackPageEntry(
                entry,
                index,
                None
                if isinstance(entry, fallback_layout.FallbackTitleEntry)
                else entry.line_number,
            )
            for index, entry in enumerate(entries)
        ),
    )


def _row(rows: LineRows, entry: fallback_layout.FallbackEntry, index: int) -> flow.Node:
    """Return one title or line as a row."""
    key = f"p1-fallback-{index}"
    if isinstance(entry, fallback_layout.FallbackTitleEntry):
        return rows.title(key, entry.title)
    return rows.line(key, entry.text, entry.line_number, space_after_mm=rows.size.row_gap)
