"""Small designs outside the package, for template settings that no built-in design uses."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import mkdtemp

import pypdfium2 as pdfium
from PIL import ImageDraw, ImageOps

from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_design_style
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.types import RenderInputs, RenderResult
from tests.support.samples import LAID_OUT_PAPERS
from tests.support.template_samples import inputs_for

A4, LETTER = LAID_OUT_PAPERS[:2]
INK = "#14285a"
STYLES = {
    "body": {"family": "Helvetica", "size_pt": 10, "color": INK},
    "strong": {"family": "Helvetica", "size_pt": 10, "style": "B", "color": "#961414"},
    "numeral": {"family": "Times", "size_pt": 34, "style": "B", "color": "#961414"},
    "label": {"family": "Public Sans", "size_pt": 8, "color": INK, "char_spacing_pt": 0.6},
}
QR = {"key": "code", "kind": "image", "box": [60, 200, 80, 80], "qr_slot": 0}


def write_design(root: Path, elements: list[dict], components: dict | None = None) -> Path:
    """Write a design for backup pages; loaded designs are cached, so each has its own directory."""

    directory = Path(mkdtemp(dir=root))
    support = {"minimum_width_mm": 148.0, "minimum_height_mm": 210.0}
    definition = {
        "schema_version": 2,
        "name": "external",
        "style": "style.json",
        "documents": ["main"],
        "page_support": {"main": support},
    }
    template = {
        "styles": STYLES,
        "components": components or {},
        "documents": {"main": {"first": {"elements": elements}}},
    }
    (directory / "design.json").write_text(json.dumps(definition))
    (directory / "style.json").write_text(json.dumps({"name": "external", "template": template}))
    return directory


def load_elements(root: Path, *elements: dict) -> None:
    load_design_style(write_design(root, list(elements)))


def plan_elements(
    root: Path, *elements: dict, size: PaperSize = A4, components: dict | None = None
) -> dict[str, PaintPlan]:
    """Lay out one page and return its plans by element key."""

    directory = write_design(root, list(elements), components)
    inputs = inputs_for(directory, str(directory), "main", size=size)
    (page,) = plan_document(build_document_surface(inputs), inputs).page_plans
    return {plan.component_id.removeprefix("p1-"): plan for plan in page.plans}


def render_elements(
    root: Path, *elements: dict, size: PaperSize = A4, components: dict | None = None
) -> tuple[RenderInputs, RenderResult]:
    directory = write_design(root, list(elements), components)
    inputs = inputs_for(directory, str(directory), "main", size=size)
    return inputs, render_frames_to_pdf(inputs)


def ink_outside(path: Path, regions) -> tuple[int, int, int, int] | None:
    """Return the bounds, in tenths of a millimeter, of ink on page one outside the regions."""

    with pdfium.PdfDocument(path) as document:
        ink = ImageOps.invert(document[0].render(scale=254 / 72).to_pil().convert("L"))
    draw = ImageDraw.Draw(ink)
    for region in regions:
        # Edge smoothing may color the next pixel.
        left, top, right, bottom = (round(value * 10) for value in edges(region))
        draw.rectangle((left - 1, top - 1, right + 1, bottom + 1), fill=0)
    # Smoothing also leaves a trace of gray, invisible in print, one pixel further away.
    return ink.point(lambda value: 255 if value >= 16 else 0).getbbox()


def edges(rect) -> tuple[float, float, float, float]:
    return rect.x_mm, rect.y_mm, rect.right_mm, rect.bottom_mm
