"""Discover a template and execute the shared PDF engine."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ethernity.page_sizes import PaperSize
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import load_design_definition
from ethernity.render.direct_pdf import document
from ethernity.render.direct_pdf.artwork import Artwork
from ethernity.render.direct_pdf.artwork_codes import QrPages, page_name, qr_pages
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.page_elements import PageElement, PageElements, page_elements
from ethernity.render.direct_pdf.page_geometry import resolve_page_geometry
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.doc_types import DOC_TYPE_KIT, DOC_TYPE_MAIN
from ethernity.render.types import RenderedDocumentSummary, RenderInputs, RenderResult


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
    return plan_document(document.build_document_surface(inputs), inputs).document_summary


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
    surface = document.build_surface(paper.width_mm, paper.height_mm)
    painter = Artwork(surface, template, PdfRect(0.0, 0.0, paper.width_mm, paper.height_mm))
    where = page_name(definition.name, kind, paper)
    return qr_pages(painter, template.document(kind), values or {}, where=where)


def plan_page_elements(
    design_name: str | Path,
    paper: PaperSize,
    doc_type: str,
    values: Mapping[str, str | int] | None = None,
    *,
    page_number: int = 1,
    page_count: int | None = None,
    codes: int | None = None,
) -> PageElements:
    """Return where a design puts the elements of one page: its texts, panels, rules and codes.

    Nothing is rendered and no document is needed. The page is laid out by the engine that
    prints it, so a stack, a group or a grid has its elements where they are printed, but
    for what follows from the rows, below. A page counts as one of the last pages of its
    document, which show no codes, only when ``page_count`` says so.

    ``values`` are the words of the document that are known, by their names in the design.
    A word that is not given prints as a dash, an element that is shown only with that word
    is left out, and a text that prints it has no ``text``. A place can depend on the words:
    text that takes more lines when it is printed moves what stands below it in a stack.

    ``codes`` is how many QR codes the whole backup or kit has. While it is None each of its
    pages shows all the codes it holds. A sheet shows its one code. The rows of a document,
    which are its fallback text and the lines of its table, are not on the page. The stack
    that takes them is there with its panel, as high as it is when the rows fill it. So what
    a design places by the height of its rows is where it stands beside the longest text:
    some designs print the code of a sheet lower, or larger, above a shorter text than it
    is returned here.

    A design that does not print the document on the paper is refused as it is when the
    document is rendered, and every refusal is a ValueError.
    """
    kind = doc_type.strip().lower()
    definition = load_design_definition(design_name)
    if not definition.supports_doc_type(kind):
        raise ValueError(f"design {definition.name!r} does not support {kind!r}")
    definition.require_page_size(kind, paper)
    template = load_page_template(design_name, paper)
    surface = document.build_surface(paper.width_mm, paper.height_mm)
    painter = Artwork(surface, template, PdfRect(0.0, 0.0, paper.width_mm, paper.height_mm))
    return page_elements(
        painter,
        kind,
        values or {},
        page_number=page_number,
        page_count=page_count,
        codes=codes,
        where=page_name(definition.name, kind, paper),
    )


__all__ = [
    "PageElement",
    "PageElements",
    "plan_page_elements",
    "plan_qr_pages",
    "plan_document_summary",
    "render_frames_to_pdf",
]
