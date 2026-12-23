"""Measured recovery content placed in the template's original document regions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import groupby

from ethernity.render.direct_pdf import fallback_layout
from ethernity.render.direct_pdf.artwork import (
    Artwork,
    document_values,
    expanded_elements,
    place_elements,
    text_style,
)
from ethernity.render.direct_pdf.artwork_metadata import metadata_plans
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
from ethernity.render.template import (
    FallbackProfile,
    LayoutElement,
    MetadataArtwork,
    PageArtwork,
    PassphraseLayout,
    RecoveryArtwork,
)
from ethernity.render.types import FallbackSummary, RenderInputs


def profile(
    painter: Artwork, data: FallbackProfile
) -> fallback_layout.ResponsiveFallbackPageProfile:
    x, y, width, height = data.box
    sx, sy = painter.scale
    return fallback_layout.ResponsiveFallbackPageProfile(
        PdfRect(x * sx, y * sy, width * sx, height * sy),
        fallback_layout.ResponsiveFallbackSpec(
            4,
            data.row_height * min(1, sy),
            text_style(painter.definition, data.body_style),
            text_style(painter.definition, data.number_style),
            data.left * sx,
            data.right * sx,
            data.reserved,
            data.number_gap * sx,
            data.number_width * sx,
            data.number_padding * sx,
            data.inline_number,
            data.safety,
            data.columns,
            data.column_gap * sx,
            data.number_maximum_width * sx if data.number_maximum_width is not None else None,
        ),
    )


def fallback_plans(
    painter: Artwork, data: FallbackProfile, page: fallback_layout.FallbackPage
) -> list[PaintPlan]:
    area = data.box
    resolved = profile(painter, data)
    capacity = fallback_layout.fallback_capacity(
        resolved.area, row_height_mm=resolved.spec.row_height_mm, reserved_height_mm=data.reserved
    )
    row_height = (
        area[3] / capacity if data.fill_rows else resolved.spec.row_height_mm / painter.scale[1]
    )
    result = []
    row_elements = _numbered_row(painter, data, page)
    for section, rows in groupby(page.entries, key=lambda row: row.entry.section_index):
        rows = tuple(rows)
        start, end = min(row.row_index for row in rows), max(row.row_index for row in rows)
        result.extend(
            place_elements(
                painter,
                data.section,
                {},
                area[0],
                area[1] + start * row_height,
                f"p{page.page_number}-fallback-section-{section}",
                (end - start + 1) * row_height,
                area[2],
            )
        )
        for row in rows:
            title = isinstance(row.entry, fallback_layout.FallbackTitleEntry)
            values: dict[str, str | int]
            if isinstance(row.entry, fallback_layout.FallbackTitleEntry):
                values = {"title": row.entry.title}
            else:
                assert row.display_line_number is not None
                values = {"payload": row.entry.text, "number": row.display_line_number}

            elements = data.title if title else row_elements
            result.extend(
                place_elements(
                    painter,
                    elements,
                    values,
                    area[0] + row.column_index * (area[2] + data.column_gap) / data.columns,
                    area[1] + row.row_index * row_height,
                    f"p{page.page_number}-fallback-{section}-{row.row_index}-{row.column_index}",
                )
            )
    if data.empty:
        used = {row.row_index for row in page.entries}
        for index in range(capacity):
            if index not in used:
                result.extend(
                    place_elements(
                        painter,
                        data.empty,
                        {},
                        area[0],
                        area[1] + index * row_height,
                        f"p{page.page_number}-fallback-empty-{index}",
                    )
                )
    return result


def _numbered_row(
    painter: Artwork, data: FallbackProfile, page: fallback_layout.FallbackPage
) -> tuple[LayoutElement, ...]:
    """Grow the number gutter and consume the same width from the payload card."""
    if data.inline_number:
        return data.row
    spec = profile(painter, data).spec
    width = (
        fallback_layout.measured_fallback_number_width(
            painter.surface,
            page,
            style=spec.number_style,
            minimum_width_mm=spec.number_minimum_width_mm,
            padding_mm=spec.number_padding_mm,
            maximum_width_mm=spec.number_maximum_width_mm,
        )
        / painter.scale[0]
    )
    extra = width - data.number_width
    elements = expanded_elements(painter.definition, data.row)
    payload = next(element for element in elements if element.is_payload)
    payload_left, _, payload_width, _ = payload.box
    adjusted = []
    for element in elements:
        x, y, w, h = element.box
        if element.is_number:
            w += extra
        elif (element.kind == "panel" or element.is_payload) and (
            x <= payload_left and x + w >= payload_left + payload_width
        ):
            x += extra
            w -= extra
        adjusted.append(element.with_box((x, y, w, h)))
    return tuple(adjusted)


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
    values.update(
        passphrase="\n".join(fields.passphrase.value_lines),
        quorum="\n".join(fields.quorum.value_lines),
        signing_public_key="\n".join(fields.signing_key.value_lines),
        signing_public_key_inline=" ".join(fields.signing_key.value_lines),
        print_mode=pagination.inline_meta.passphrase_print_mode,
        page="Page 1 / 1",
    )
    shift_y = 0.0
    if spec.metadata:
        shift_y = metadata_plans(painter, spec.metadata, fields, values, "measure").shift_y
        spec = _shift_profiles(spec, spec.metadata, shift_y)
    fallback = fallback_layout.resolve_responsive_fallback_pagination(
        painter.surface,
        inputs.fallback_sections or (),
        first_profile=profile(painter, spec.first),
        continuation_profile=profile(painter, spec.continuation),
        first_page_single_section=context.capabilities.recovery_first_page_single_section,
        section_gap_rows=spec.section_gap_rows,
    )
    values["page_count"] = len(fallback.pages) + len(pagination.continuation_pages)
    pages = []
    for page in fallback.pages:
        values["page"] = f"Page {page.page_number} / {values['page_count']}"
        page_fields = _page_fields(fields, page.page_number, bool(pagination.continuation_pages))
        art = document.page(page.page_number)
        pages.append(_fallback_page(painter, spec, art, page, page_fields, values, shift_y))
    for part in pagination.continuation_pages:
        number = len(pages) + 1
        pages.append(_passphrase_page(painter, spec.passphrase.page, part, number, values))
    return pages, fallback_layout.build_fallback_summary(inputs, fallback.sections, fallback.pages)


def _paginate_passphrase(
    painter: Artwork, spec: PassphraseLayout, meta: RecoveryMeta
) -> RecoveryPassphrasePagination:
    if (
        spec.single_line
        and meta.passphrase_lines
        and meta.passphrase_print_mode == PASSPHRASE_PRINT_MODE_LITERAL
    ):
        meta = replace(meta, passphrase_lines=(" ".join(meta.passphrase_lines),))
    sx, sy = painter.scale
    _, _, continuation_width, continuation_height = spec.continuation_box
    return paginate_recovery_passphrase(
        painter.surface,
        meta,
        style=text_style(painter.definition, spec.style),
        guidance_style=text_style(painter.definition, spec.guidance_style),
        max_width_mm=spec.width * sx,
        inline_height_mm=spec.height,
        continuation_width_mm=continuation_width * sx,
        continuation_height_mm=continuation_height * sy,
        line_height_multiplier=spec.line_height,
    )


def _shift_profiles(
    spec: RecoveryArtwork, metadata: MetadataArtwork, shift_y: float
) -> RecoveryArtwork:
    """Give the fallback text the space that the measured metadata leaves."""

    if metadata.flow == "boxes" and not metadata.bottom_anchor:
        return spec

    def shifted(data: FallbackProfile) -> FallbackProfile:
        x, y, width, height = data.box
        box = (
            (x, y, width, height + shift_y)
            if metadata.bottom_anchor
            else (x, y + shift_y, width, height - shift_y)
        )
        return data.model_copy(update={"box": box})

    update = {"first": shifted(spec.first)}
    if metadata.repeat_on_continuation and not metadata.bottom_anchor:
        update["continuation"] = shifted(spec.continuation)
    return spec.model_copy(update=update)


def _fallback_page(
    painter: Artwork,
    spec: RecoveryArtwork,
    art: PageArtwork,
    page: fallback_layout.FallbackPage,
    fields: RecoveryFields,
    values: Mapping[str, str | int],
    shift_y: float,
) -> list[PaintPlan]:
    prefix = f"p{page.page_number}"
    is_first = page.page_number == 1
    metadata = spec.metadata
    if metadata and not is_first:
        repeated = metadata.repeat_on_continuation and metadata.flow != "boxes"
        metadata = metadata if repeated else None
    if metadata and shift_y:
        art = _shift_artwork(painter, art, metadata, shift_y)
    plans = painter.paint_plans(art, {**values, "page_number": page.page_number}, prefix=prefix)
    if metadata:
        plans.extend(metadata_plans(painter, metadata, fields, values, prefix).plans)
    plans.extend(fallback_plans(painter, spec.first if is_first else spec.continuation, page))
    return plans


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


def _shift_artwork(
    painter: Artwork, art: PageArtwork, metadata_spec: MetadataArtwork, delta: float
) -> PageArtwork:
    elements = []
    for element in expanded_elements(painter.definition, art.elements):
        x, y, w, h = element.box
        if metadata_spec.shift_start - 1e-6 <= y < metadata_spec.shift_end - 1e-6:
            y += delta
        if element.key.endswith("fallback-panel"):
            y += delta
            h -= delta
        elements.append(element.with_box((x, y, w, h)))
    return art.model_copy(update={"elements": tuple(elements)})


def _page_fields(
    fields: RecoveryFields, page_number: int, has_continuation: bool
) -> RecoveryFields:
    if page_number > 1 and has_continuation:
        return replace(fields, passphrase=replace(fields.passphrase, value_lines=(), guidance=""))
    return fields
