"""One document engine for data-only PDF templates."""

from __future__ import annotations

from itertools import combinations

from ethernity.qr.codec import QrConfig
from ethernity.render.checks import build_rendered_document_summary
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.direct_pdf.artwork import Artwork, document_values
from ethernity.render.direct_pdf.artwork_inventory import inventory_document
from ethernity.render.direct_pdf.artwork_recovery import recovery_document
from ethernity.render.direct_pdf.artwork_sheet import sheet_document
from ethernity.render.direct_pdf.components import (
    ImageBoxPlan,
    TextPlan,
    VectorPathPlan,
)
from ethernity.render.direct_pdf.document import DirectPdfDocumentPlan
from ethernity.render.direct_pdf.page import (
    InkRegions,
    LayoutRegion,
    PaintPlan,
    SeparationConstraint,
    build_page_plan,
)
from ethernity.render.direct_pdf.page_geometry import resolve_page_geometry
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)
from ethernity.render.types import FallbackSummary, RenderInputs


def plan_document(surface: PdfSurface, inputs: RenderInputs) -> DirectPdfDocumentPlan:
    """Validate once, compose measured blocks, and account for every payload."""
    kind = inputs.doc_type.strip().lower()
    _validate_inputs(kind, inputs)
    context = document_inputs.build_document_render_context(inputs, doc_type=kind)
    geometry = resolve_page_geometry(inputs)
    template = load_page_template(inputs.design_name, geometry.paper)
    painter = Artwork(surface, template, geometry.rect)
    fallback: FallbackSummary | None = None
    payloads: tuple[bytes | str, ...] = ()
    if kind in (DOC_TYPE_MAIN, DOC_TYPE_KIT):
        payloads = document_inputs.resolved_qr_payloads(inputs)
        pages = _qr_document(painter, inputs, context, payloads)
    elif kind == DOC_TYPE_RECOVERY:
        pages, fallback = recovery_document(painter, inputs, context)
    elif kind in (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD):
        payloads = (document_inputs.resolved_single_qr_payload(inputs),)
        pages, fallback = sheet_document(painter, inputs, context, payloads[0])
    else:
        pages = inventory_document(painter, inputs, context)
    page_plans = tuple(
        build_page_plan(
            page_number=number,
            rect=painter.page,
            plans=content,
            separation_constraints=(
                *_content_constraints(content),
                *_ink_constraints(content),
                *_covered_qr_constraints(content),
            ),
        )
        for number, content in enumerate(pages, 1)
    )
    summary = build_rendered_document_summary(
        inputs,
        qr_payloads=payloads,
        encoded_payload_count=len(inputs.frames),
        physical_qr_count=len(payloads),
        physical_qr_payload_indexes=tuple(range(len(payloads))),
        page_count=len(pages),
        fallback_summary=fallback,
    )
    return DirectPdfDocumentPlan(page_plans, summary, fallback)


def _validate_inputs(kind: str, inputs: RenderInputs) -> None:
    if kind in (DOC_TYPE_MAIN, DOC_TYPE_KIT):
        document_inputs.validate_qr_inputs(inputs, expected_doc_type=kind)
    elif kind == DOC_TYPE_RECOVERY:
        document_inputs.validate_recovery_inputs(inputs)
    elif kind in (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD):
        document_inputs.validate_single_qr_fallback_inputs(inputs, expected_doc_type=kind)
    elif kind == DOC_TYPE_KIT_INDEX:
        document_inputs.validate_kit_index_inputs(inputs)
    else:
        raise ValueError(f"unsupported document type: {kind}")


def _qr_document(
    painter: Artwork,
    inputs: RenderInputs,
    context: document_inputs.DocumentRenderContext,
    payloads: tuple[bytes | str, ...],
) -> list[list[PaintPlan]]:
    definition = painter.definition
    document = definition.document(inputs.doc_type)
    if min(document.first.qr_capacity, document.page(2).qr_capacity) < 1:
        raise ValueError("QR artwork must contain at least one slot on every page")
    items = document_inputs.qr_payload_items(payloads, config=inputs.qr_config or QrConfig())
    batches = []
    cursor = 0
    while cursor < len(items):
        page = document.page(len(batches) + 1)
        batches.append((page, items[cursor : cursor + page.qr_capacity]))
        cursor += page.qr_capacity
    values = document_values(context)
    batches.extend((page, ()) for page in document.trailing)
    values.update(page_count=len(batches), segment_count=len(items))
    return [
        painter.paint_plans(
            page, {**values, "page_number": number}, prefix=f"p{number}", items=batch
        )
        for number, (page, batch) in enumerate(batches, 1)
    ]


def _content_constraints(plans: list[PaintPlan]) -> tuple[SeparationConstraint, ...]:
    """Check visible ink and QR regions; decorative panels may contain their text."""
    regions = []
    for plan in plans:
        if isinstance(plan, TextPlan):
            if plan.layout.ink_regions is not None:
                continue
            rect = plan.layout.used_rect
        elif isinstance(plan, ImageBoxPlan):
            rect = plan.layout.rect
        else:
            continue
        if rect.width_mm > 0 and rect.height_mm > 0:
            regions.append(LayoutRegion(plan.component_id, rect))
    # For each rectangle, check the next visible rectangle in the same horizontal span.
    # If that pair is separate, every later rectangle in that span is also below it.
    regions.sort(key=lambda region: region.rect.y_mm)
    constraints = []
    for index, first in enumerate(regions):
        for second in regions[index + 1 :]:
            if min(first.rect.right_mm, second.rect.right_mm) > max(
                first.rect.x_mm, second.rect.x_mm
            ):
                constraints.append(SeparationConstraint(f"content-{index}", first, second))
                break
    return tuple(constraints)


def _ink_constraints(plans: list[PaintPlan]) -> tuple[SeparationConstraint, ...]:
    """Keep the glyphs of turned text off every other text and QR code near it."""
    placed: list[tuple[PdfRect, InkRegions, bool]] = []
    for plan in plans:
        if isinstance(plan, TextPlan):
            rect, glyphs = plan.layout.used_rect, plan.layout.ink_regions
        elif isinstance(plan, ImageBoxPlan):
            rect, glyphs = plan.layout.rect, None
        else:
            continue
        rects = (rect,) if glyphs is None else glyphs
        if rects and rect.width_mm > 0 and rect.height_mm > 0:
            placed.append((rect, InkRegions(plan.component_id, rects), glyphs is not None))
    return tuple(
        SeparationConstraint(f"{first.region_id} beside {second.region_id}", first, second)
        for (area, first, turned), (other, second, other_turned) in combinations(placed, 2)
        if (turned or other_turned) and area.overlaps(other)
    )


def _covered_qr_constraints(plans: list[PaintPlan]) -> tuple[SeparationConstraint, ...]:
    """Keep a path off every QR code that is already painted; the code may still cover a path."""
    constraints = []
    codes: list[LayoutRegion] = []
    for plan in plans:
        region = LayoutRegion(plan.component_id, plan.layout.rect)
        if isinstance(plan, ImageBoxPlan):
            codes.append(region)
        elif isinstance(plan, VectorPathPlan):
            constraints.extend(
                SeparationConstraint(f"{plan.component_id} over {code.region_id}", region, code)
                for code in codes
                if region.rect.overlaps(code.rect)
            )
    return tuple(constraints)
