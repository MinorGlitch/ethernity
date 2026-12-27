"""Discover a template and execute the shared PDF engine."""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from ethernity.page_sizes import PaperSize
from ethernity.render.copy_catalog import build_copy_bundle, build_instruction_copy
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import load_design_definition
from ethernity.render.direct_pdf import document
from ethernity.render.direct_pdf.artwork import Artwork, copy_values, in_capitals_too
from ethernity.render.direct_pdf.artwork_codes import QrPages, page_name, qr_pages
from ethernity.render.direct_pdf.document_inputs import origin_payload
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.page_elements import (
    LineColumn,
    PageElement,
    PageElements,
    TextSetting,
    page_elements,
)
from ethernity.render.direct_pdf.page_geometry import resolve_page_geometry
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.doc_types import DOC_TYPE_KIT, DOC_TYPE_MAIN
from ethernity.render.recovery_meta import RecoveryMeta
from ethernity.render.types import (
    DocumentOrigin,
    RenderedDocumentSummary,
    RenderInputs,
    RenderResult,
    ShardPosition,
)

# The surfaces that pages are measured with, by the size of their paper, and how many are kept.
_MEASURING: dict[tuple[float, float], FpdfSurface] = {}
_MEASURING_ONE_PAGE = threading.Lock()
_PAPERS_KEPT = 4


@contextmanager
def _measuring_surface(paper: PaperSize) -> Iterator[FpdfSurface]:
    """Lend the surface that the pages of a paper are measured with.

    A new surface reads again every font that it measures with, which takes about as long as
    laying out a page, and it keeps the files of those fonts open. Nothing is painted on a
    surface that only measures, so one serves all pages of its size. A surface is not made
    for two threads at once: one page is measured at a time. It outlives the document, so it
    does not keep the texts of a page.
    """
    size = (paper.width_mm, paper.height_mm)
    with _MEASURING_ONE_PAGE:
        if size not in _MEASURING:
            if len(_MEASURING) >= _PAPERS_KEPT:
                _close_measuring_surfaces()
            _MEASURING[size] = document.build_surface(*size)
        surface = _MEASURING[size]
        try:
            yield surface
        finally:
            surface.forget_measurements()


def _close_measuring_surfaces() -> None:
    for surface in _MEASURING.values():
        surface.close()
    _MEASURING.clear()


def _require_supported(inputs: RenderInputs) -> str:
    if not inputs.frames and (inputs.render_qr or inputs.render_fallback):
        raise ValueError("frames cannot be empty when QR or fallback rendering is enabled")
    definition = load_design_definition(inputs.design_name)
    if not definition.supports_doc_type(inputs.doc_type):
        raise ValueError(f"design {definition.name!r} does not support {inputs.doc_type!r}")
    definition.require_page_size(inputs.doc_type, resolve_page_geometry(inputs).paper)
    return definition.name


def render_frames_to_pdf(inputs: RenderInputs) -> RenderResult:
    style_name = _require_supported(inputs)
    return document.render_document_plan(
        inputs,
        style_name=style_name,
        builder=plan_document,
        creation_date=document.explicit_creation_date(inputs),
    )


def plan_document_summary(inputs: RenderInputs) -> RenderedDocumentSummary:
    _require_supported(inputs)
    surface = document.build_document_surface(inputs)
    try:
        return plan_document(surface, inputs).document_summary
    finally:
        surface.close()


def plan_qr_pages(
    design_name: str | Path,
    paper: PaperSize,
    doc_type: str,
    values: Mapping[str, str | int] | None = None,
) -> QrPages:
    """Return how many QR codes each page of a backup or a kit holds, and where they stand.

    Nothing is rendered and no code is needed. The renderer cuts a document into pages with
    the same measure, so ``split`` and ``page_count`` of the result are what is printed.

    ``values`` are the words of the document. They matter only to a design that stacks text
    beside its codes and lets it take the room it needs: give the values the document is
    printed with. No design that comes with Ethernity does so. A design that does not print
    the document on the paper is refused as it is when the document is rendered.
    """
    kind = doc_type.strip().lower()
    if kind not in (DOC_TYPE_MAIN, DOC_TYPE_KIT):
        raise ValueError(f"only a backup or a kit has pages of QR codes, not {doc_type!r}")
    definition = load_design_definition(design_name)
    if not definition.supports_doc_type(kind):
        raise ValueError(f"design {definition.name!r} does not support {kind!r}")
    definition.require_page_size(kind, paper)
    template = load_page_template(design_name, paper)
    where = page_name(definition.name, kind, paper)
    with _measuring_surface(paper) as surface:
        painter = Artwork(surface, template, PdfRect(0.0, 0.0, paper.width_mm, paper.height_mm))
        return qr_pages(painter, template.document(kind), values or {}, where=where)


def plan_document_words(
    doc_type: str,
    *,
    origin: DocumentOrigin,
    shard: ShardPosition | None = None,
    recovery_meta: RecoveryMeta | None = None,
) -> dict[str, str | int]:
    """Return the words of a document that are known before it exists, by their names in a design.

    These are its copy and its instructions, each once more in capitals, as they are when the
    document is printed. What only a printed document has is not among them: its ID, its date,
    the name of the program and the numbers of a shard. ``recovery_meta`` has the recovery
    details of a recovery document, which decide some of its words.
    A kit index gets the words of an index that lists shards: its rows decide them.
    """
    kind = doc_type.strip().lower()
    context = {"origin": origin_payload(origin)}
    copy = build_copy_bundle(
        doc_type=kind, context=context, shard=shard, recovery_meta=recovery_meta
    )
    instructions = build_instruction_copy(
        doc_type=kind, context=context, shard=shard, recovery_meta=recovery_meta
    )
    return in_capitals_too(copy_values(copy, instructions.label, instructions.lines))


def plan_page_elements(
    design_name: str | Path,
    paper: PaperSize,
    doc_type: str,
    values: Mapping[str, str | int] | None = None,
    *,
    page_number: int = 1,
    page_count: int | None = None,
    codes: int | None = None,
    rows: int | None = None,
    recovery_meta: RecoveryMeta | None = None,
) -> PageElements:
    """Return where a design puts the elements of one page: its texts, panels, rules and codes.

    Nothing is rendered and no document is needed. The page is laid out by the engine that
    prints it, so a stack, a group or a grid has its elements where they are printed, but
    for what follows from the rows, below. A page counts as one of the last pages of its
    document, which show no codes, only when ``page_count`` says so.

    ``values`` are the words of the document that are known, by their names in the design.
    A word that is not given prints as a dash, or as 0 where the design asks for a number,
    an element that is shown only with that word is left out, and a text that prints it has
    no ``text``. A place can depend on the words: text that takes more lines when it is
    printed moves what stands below it in a stack.

    ``codes`` is how many QR codes the whole backup or kit has. While it is None each of its
    pages shows all the codes it holds. A sheet shows its one code.

    ``rows`` is how many rows the document has for the page: lines of fallback text, below
    the one title that a sheet has, or components of an inventory. More than the page holds
    count as a full page, but a sheet, which has one page, is refused. While it is None the
    rows fill the page. What a design places by the height of its rows depends on this:
    some designs print the code of a sheet lower, or larger, above a shorter text. The rows
    are not among the elements. ``PageElements.rows`` and ``PageElements.columns`` have them.

    ``recovery_meta`` has the recovery details of a recovery document. Their words are added
    to ``values``, as they are when it is printed: many designs put the text below them.

    A design that does not print the document on the paper is refused as it is when the
    document is rendered, and every refusal is a ValueError.
    """
    kind = doc_type.strip().lower()
    definition = load_design_definition(design_name)
    if not definition.supports_doc_type(kind):
        raise ValueError(f"design {definition.name!r} does not support {kind!r}")
    definition.require_page_size(kind, paper)
    template = load_page_template(design_name, paper)
    with _measuring_surface(paper) as surface:
        painter = Artwork(surface, template, PdfRect(0.0, 0.0, paper.width_mm, paper.height_mm))
        return page_elements(
            painter,
            kind,
            values or {},
            page_number=page_number,
            page_count=page_count,
            codes=codes,
            rows=rows,
            recovery_meta=recovery_meta,
            where=page_name(definition.name, kind, paper),
        )


__all__ = [
    "LineColumn",
    "PageElement",
    "PageElements",
    "TextSetting",
    "plan_document_words",
    "plan_page_elements",
    "plan_qr_pages",
    "plan_document_summary",
    "render_frames_to_pdf",
]
