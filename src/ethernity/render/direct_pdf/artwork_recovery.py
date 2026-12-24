"""Recovery documents: fallback lines as rows of the page's stack, and a long passphrase."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import groupby

from ethernity.encoding.zbase32 import ZBASE32_ALPHABET
from ethernity.render.direct_pdf import fallback_layout, flow
from ethernity.render.direct_pdf.artwork import (
    Artwork,
    RowsPlace,
    document_values,
    expanded_elements,
    text_style,
)
from ethernity.render.direct_pdf.document_inputs import DocumentRenderContext
from ethernity.render.direct_pdf.metadata import RecoveryFields, recovery_fields
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.recovery_metadata import (
    RecoveryPassphraseContinuationPage,
    RecoveryPassphrasePagination,
    paginate_recovery_passphrase,
)
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.recovery_meta import PASSPHRASE_PRINT_MODE_LITERAL, RecoveryMeta
from ethernity.render.template import FallbackProfile, PageArtwork, PassphraseLayout
from ethernity.render.types import FallbackSummary, RenderInputs

_GROUP_SIZE = 4


@dataclass(frozen=True)
class _PageRows:
    """The stack of a page class that takes the fallback lines, and how they are counted."""

    place: RowsPlace
    data: FallbackProfile
    pitch_mm: float

    @property
    def area(self) -> PdfRect:
        return PdfRect(0, 0, self.place.room.width_mm, self.place.room.height_mm)

    @property
    def row_height_mm(self) -> float:
        """Return the height of a row; rows that fill share out the room of their stack."""
        if not self.data.fill_rows:
            return self.pitch_mm
        return self.place.room.height_mm / self.capacity

    @property
    def capacity(self) -> int:
        return fallback_layout.fallback_capacity(
            self.area, row_height_mm=self.pitch_mm, reserved_height_mm=0
        )


def recovery_document(
    painter: Artwork, inputs: RenderInputs, context: DocumentRenderContext
) -> tuple[list[list[PaintPlan]], FallbackSummary]:
    document = painter.definition.document(inputs.doc_type)
    spec = document.recovery
    meta = inputs.recovery_meta
    if spec is None or meta is None:
        raise ValueError("Recovery artwork requires recovery metadata and layout")
    pagination = _paginate_passphrase(painter, spec.passphrase, meta)
    fields = recovery_fields(
        pagination.inline_meta, single_line_passphrase=spec.passphrase.single_line
    )
    values = document_values(context)
    values.update(fields.values())
    values.update(
        print_mode=pagination.inline_meta.passphrase_print_mode,
        page="Page 1 / 1",
        page_number=1,
        page_count=1,
    )
    later = {**values, **_later_fields(fields, bool(pagination.continuation_pages)).values()}

    first = _page_rows(painter, spec.first, document.first, values, "p1")
    continuation = _page_rows(painter, spec.continuation, document.page(2), later, "p2")
    fallback = fallback_layout.resolve_responsive_fallback_pagination(
        painter.surface,
        inputs.fallback_sections or (),
        first_profile=_profile(painter, first),
        continuation_profile=_profile(painter, continuation),
        first_page_single_section=context.capabilities.recovery_first_page_single_section,
        section_gap_rows=spec.section_gap_rows,
    )

    count = len(fallback.pages) + len(pagination.continuation_pages)
    pages = []
    for page in fallback.pages:
        number = page.page_number
        shown = {
            **(values if number == 1 else later),
            "page": f"Page {number} / {count}",
            "page_number": number,
            "page_count": count,
        }
        data = spec.first if number == 1 else spec.continuation
        pages.append(fallback_page_plans(painter, document.page(number), data, shown, page))
    values["page_count"] = count
    for part in pagination.continuation_pages:
        number = len(pages) + 1
        pages.append(_passphrase_page(painter, spec.passphrase.page, part, number, values))
    return pages, fallback_layout.build_fallback_summary(inputs, fallback.sections, fallback.pages)


def fallback_page_plans(
    painter: Artwork,
    art: PageArtwork,
    data: FallbackProfile,
    values: Mapping[str, str | int],
    page: fallback_layout.FallbackPage,
) -> list[PaintPlan]:
    """Paint a page with its fallback lines as the rows of the stack that takes them."""
    prefix = f"p{page.page_number}"
    rows = _page_rows(painter, data, art, values, prefix)
    return painter.paint_plans(art, values, prefix=prefix, rows=_fallback_rows(painter, rows, page))


def _page_rows(
    painter: Artwork,
    data: FallbackProfile,
    art: PageArtwork,
    values: Mapping[str, str | int],
    prefix: str,
) -> _PageRows:
    """Return the stack with rows of a page and the room the rest of the page leaves it."""
    place = painter.rows_place(art, values, prefix=prefix)
    return _PageRows(place, data, data.row_height * min(1, place.factors[1]))


def _profile(painter: Artwork, rows: _PageRows) -> fallback_layout.ResponsiveFallbackPageProfile:
    """Say how long a line is: as wide as the text of the row template that prints it.

    A number printed in the text of the line takes its width from the line; a number in a
    text of its own keeps the width the row gives it.
    """
    place, data = rows.place, rows.data
    gaps = (data.columns - 1) * place.column_gap_mm
    cell = flow.Size((place.room.width_mm - gaps) / data.columns, rows.row_height_mm)
    values = {"payload": ZBASE32_ALPHABET[0], "number": 0}
    payload = painter.text_room(place, "row", "payload", values, cell)
    inline = "{number" in payload.element.text
    number_width = (
        0.0 if inline else painter.text_room(place, "row", "number", values, cell).width_mm
    )
    body = text_style(painter.definition, data.body_style)
    return fallback_layout.ResponsiveFallbackPageProfile(
        rows.area,
        fallback_layout.ResponsiveFallbackSpec(
            _GROUP_SIZE,
            rows.pitch_mm,
            body,
            body,
            max(0.0, cell.width_mm - payload.width_mm - number_width),
            0.0,
            0.0,
            0.0,
            number_width,
            0.0,
            inline,
            data.safety,
            data.columns,
            place.column_gap_mm,
            None if inline else number_width,
        ),
    )


def _fallback_rows(
    painter: Artwork, rows: _PageRows, page: fallback_layout.FallbackPage
) -> list[flow.Node]:
    """Return the lines of a page as rows of one height, each section on its card."""
    templates = rows.place.element.stack.rows if rows.place.element.stack else {}
    prefix = f"p{page.page_number}-fallback"
    slots: dict[int, list[fallback_layout.FallbackPageEntry]] = {}
    for entry in page.entries:
        slots.setdefault(entry.row_index, []).append(entry)

    def section_of(index: int) -> int | None:
        return slots[index][0].entry.section_index if index in slots else None

    result: list[flow.Node] = []
    last = rows.capacity if "empty" in templates else max(slots) + 1
    for section, indexes in groupby(range(last), key=section_of):
        built = [_slot(painter, rows, prefix, index, slots.get(index, ())) for index in indexes]
        if section is None or "section" not in templates:
            result.extend(built)
            continue
        key = f"{prefix}-section-{section}"
        card = painter.row_node(rows.place, "section", {}, key)
        lines = flow.Stack(f"{key}-rows", flow.Sizing(), tuple(built))
        result.append(flow.Stack(key, flow.Sizing(), (card, lines), "layers"))
    return result


def _slot(
    painter: Artwork,
    rows: _PageRows,
    prefix: str,
    index: int,
    entries: Sequence[fallback_layout.FallbackPageEntry],
) -> flow.Node:
    """Return one row of the page: a title, the lines of its columns, or nothing."""
    place, height = rows.place, rows.row_height_mm
    templates = place.element.stack.rows if place.element.stack else {}
    if not entries:
        if "empty" in templates:
            return painter.row_node(place, "empty", {}, f"{prefix}-empty-{index}", height_mm=height)
        return flow.Stack(f"{prefix}-gap-{index}", flow.Sizing(height=height), ())
    cells: list[flow.Node | None] = [None] * rows.data.columns
    for placed in entries:
        entry = placed.entry
        key = f"{prefix}-{entry.section_index}-{index}-{placed.column_index}"
        if isinstance(entry, fallback_layout.FallbackTitleEntry):
            return painter.row_node(place, "title", {"title": entry.title}, key, height_mm=height)
        assert placed.display_line_number is not None
        values = {"payload": entry.text, "number": placed.display_line_number}
        cells[placed.column_index] = painter.row_node(place, "row", values, key, height_mm=height)
    if len(cells) == 1 and cells[0] is not None:
        return cells[0]
    return painter.cells_node(place, f"{prefix}-row-{index}", cells, height)


def _paginate_passphrase(
    painter: Artwork, spec: PassphraseLayout, meta: RecoveryMeta
) -> RecoveryPassphrasePagination:
    if (
        spec.single_line
        and meta.passphrase_lines
        and meta.passphrase_print_mode == PASSPHRASE_PRINT_MODE_LITERAL
    ):
        meta = replace(meta, passphrase_lines=(" ".join(meta.passphrase_lines),))
    room = _continuation_room(painter, spec.page)
    return paginate_recovery_passphrase(
        painter.surface,
        meta,
        style=text_style(painter.definition, spec.style),
        guidance_style=text_style(painter.definition, spec.guidance_style),
        max_width_mm=spec.width * painter.scale[0],
        inline_height_mm=spec.height,
        continuation_width_mm=room.width_mm,
        continuation_height_mm=room.height_mm,
        line_height_multiplier=spec.line_height,
    )


def _continuation_room(painter: Artwork, page: PageArtwork) -> flow.Size:
    """Return the room of the text that prints a passphrase on a page of its own."""
    scale_x, scale_y = painter.scale
    for element in expanded_elements(painter.definition, page.elements):
        if "{continuation_text}" in element.text:
            _, _, width, height = element.box
            return flow.Size(width * scale_x, height * scale_y)
    raise ValueError("the passphrase page has no text that prints {continuation_text}")


def _passphrase_page(
    painter: Artwork,
    art: PageArtwork,
    part: RecoveryPassphraseContinuationPage,
    number: int,
    values: Mapping[str, str | int],
) -> list[PaintPlan]:
    return painter.paint_plans(
        art,
        {
            **values,
            "page_number": number,
            "continuation_index": part.page_index,
            "continuation_count": part.total_pages,
            "continuation_text": part.text,
            "continuation_instructions": part.instructions,
            "print_mode": part.print_mode,
        },
        prefix=f"p{number}",
    )


def _later_fields(fields: RecoveryFields, has_continuation: bool) -> RecoveryFields:
    """Return what later pages show: a passphrase that has pages of its own is not repeated."""
    if has_continuation:
        return replace(fields, passphrase=replace(fields.passphrase, value_lines=(), guidance=""))
    return fields
