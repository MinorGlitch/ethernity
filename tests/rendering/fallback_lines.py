"""A recovery document that is only fallback lines, and what a layout of it prints."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from ethernity.render.direct_pdf import engine
from ethernity.render.direct_pdf.components import TextBoxPlan
from ethernity.render.direct_pdf.document import DirectPdfDocumentPlan, build_document_surface
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.template import Template
from ethernity.render.types import FallbackSection, RenderInputs
from tests.support.template_samples import SIZES, inputs_for

MONO = {"family": "Courier", "size_pt": 7, "color": "#000000"}
ROW_MM = 4
GAP_MM = 1.5
# What a line of a core font is higher than its size.
_CORE_LINE = 1.055


def plain(
    first=(10, 40, 180, 24),
    later=None,
    *,
    columns=1,
    gap=0,
    mono=MONO,
    row_mm=ROW_MM,
    lines=None,
    styles=None,
):
    """Return a recovery document that is only a stack of fallback lines on each page.

    A row is a little lower than ``row_mm``, so a stack that many times as high holds
    exactly that many rows. ``lines`` are settings of the lines that replace these.
    """
    line_mm = _CORE_LINE * mono["size_pt"] * 25.4 / 72
    padding = round((row_mm - line_mm) / 2 - 0.005, 3)
    settings = {
        "style": "mono",
        "number_style": "mono",
        "title_style": "mono",
        "padding": [padding, 0, padding, 0],
        "gap": GAP_MM,
        "sizes": [{"columns": columns}],
        "section_gap_rows": gap,
    } | (lines or {})

    def page(box):
        stack = {"key": "lines", "kind": "stack", "box": list(box), "stack": {"lines": settings}}
        return {"elements": [stack]}

    phrase = {"key": "phrase", "kind": "text", "box": [10, 10, 100, 100], "style": "mono"}
    recovery = {
        "passphrase": {
            "page": {"elements": [phrase | {"text": "{continuation_text}"}]},
            "style": "mono",
            "guidance_style": "mono",
            "width": 100,
            "height": 20,
        },
    }
    document = {"first": page(first), "continuation": page(later or first), "recovery": recovery}
    template = {"styles": {"mono": mono} | (styles or {}), "documents": {"recovery": document}}
    return Template.model_validate_json(json.dumps(template))


def width_for(groups, mono=MONO):
    """Return a width that holds `groups` groups after a two-digit number, and no digit more."""
    character_mm = 0.6 * mono["size_pt"] * 25.4 / 72
    return (len("00.") + 5 * groups - 1 + 0.5) * character_mm + GAP_MM + 0.2


@dataclass(frozen=True)
class Line:
    """One printed fallback line: the name of its row, its number if it has one, its words."""

    key: str
    number: TextBoxPlan | None
    words: TextBoxPlan

    @property
    def text(self) -> str:
        """Return the line as a reader of the page copies it."""
        words = self.words.lines[0].text
        return words if self.number is None else f"{self.number.lines[0].text} {words}"


def lines_of(plans: list[PaintPlan]) -> list[Line]:
    """Return the fallback lines among the plans of a page, in the order they are printed."""
    texts = {plan.component_id: plan for plan in plans if isinstance(plan, TextBoxPlan)}
    return [
        Line(name.removesuffix("-words"), texts.get(name.removesuffix("words") + "number"), plan)
        for name, plan in texts.items()
        if "-fallback-" in name and name.endswith("-words")
    ]


@dataclass(frozen=True)
class LaidOut:
    """A recovery document laid out, with the surface that measured it."""

    inputs: RenderInputs
    surface: PdfSurface
    plan: DirectPdfDocumentPlan

    def page(self, number: int = 1) -> list[PaintPlan]:
        return list(self.plan.page_plans[number - 1].plans)

    def part(self, number: int, name: str):
        """Return the one plan of a page whose name ends like this."""
        (found,) = (plan for plan in self.page(number) if plan.component_id.endswith(name))
        return found


def lay_out(
    tmp_path, monkeypatch, template, *payloads, design="archive", size=SIZES[0], titled=True
) -> LaidOut:
    """Lay out a recovery document that has one section for each payload, titled or not."""
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)
    inputs = inputs_for(tmp_path, design, "recovery", size=size)
    frames = tuple(replace(inputs.frames[0], data=payload) for payload in payloads)
    sections = tuple(
        FallbackSection(f"FRAME {i}" if titled else None, frame) for i, frame in enumerate(frames)
    )
    inputs = replace(inputs, frames=frames, fallback_sections=sections)
    surface = build_document_surface(inputs)
    return LaidOut(inputs, surface, engine.plan_document(surface, inputs))
