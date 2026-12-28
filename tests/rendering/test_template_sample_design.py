"""A design outside the package that uses paths, runs, turned text and text on a circle."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import StreamObject

from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import RenderInputs, RenderResult
from ethernity.render.validation import validate_rendered_pdf_document
from tests.rendering.external_design import ink_outside
from tests.support.samples import LAID_OUT_PAPERS
from tests.support.template_samples import inputs_for

SEAL = Path(__file__).parents[1] / "fixtures/render/sample-designs/seal"
WORDS = {
    "main": ("Main Document", "About this sheet. It holds", "2026-07-06"),
    "shard": ("Shard Document", "2 of 3", "Shard 1 of 3. This shard", "2026-07-06"),
}


def render(tmp_path: Path, kind: str, size) -> tuple[RenderInputs, RenderResult]:
    payload_size = 400 if kind == "main" else 120
    inputs = inputs_for(tmp_path, str(SEAL), kind, size=size, payload_size=payload_size)
    return inputs, render_frames_to_pdf(inputs)


@pytest.mark.parametrize("size", LAID_OUT_PAPERS[:4], ids=lambda size: size.name)
@pytest.mark.parametrize("kind", ("main", "shard"))
def test_sample_design_prints_checked_documents(tmp_path, kind, size):
    inputs, result = render(tmp_path, kind, size)

    # This also decodes the QR code, inside its ring, and the fallback text of the shard.
    validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label=kind, expected_text=WORDS[kind]
    )

    (page,) = result.layout_report.pages
    regions = []
    for component in page.components:
        regions.extend(component.ink_regions or (component.used_rect or component.rect,))
    assert ink_outside(inputs.output_path, regions) is None
    turned = {
        component.component_id
        for component in page.components
        if any(line.angle_deg for line in component.text_lines)
    }
    assert {"p1-margin-0-spine", "p1-emblem-0-name", "p1-emblem-0-identifier"} <= turned


@pytest.mark.parametrize(
    ("printed", "changed"),
    (
        (rb"0\.000000 1\.000000 -1\.000000 0\.000000 ", b"0.017452 0.999848 -0.999848 0.017452 "),
        (rb"0\.978148 0\.207912 -0\.207912 0\.978148 ", b"0.880333 0.187121 -0.187121 0.880333 "),
        (rb"0\.978148 0\.207912 -0\.207912 0\.978148 ", b"1 0 0 1 "),
        (rb"(?<=-0\.207912 0\.978148 )\S+ (\S+) Tm ", rb"300.0000 \1 Tm "),
        (rb"q 0\.5608 0\.1137 0\.1137 rg(?= BT 0\.978148)", b"q 0.9 0.9 0.9 rg"),
        (rb"BT 0\.978148 0\.207912[^\n]*? ET", b""),
    ),
    ids=("angle", "size", "upright", "place", "color", "missing"),
)
def test_changed_turned_text_is_refused(tmp_path, printed, changed):
    inputs, result = render(tmp_path, "shard", LAID_OUT_PAPERS[0])
    writer = PdfWriter(clone_from=PdfReader(inputs.output_path))
    page = writer.pages[0]
    content, count = re.subn(printed, changed, page.get_contents().get_data(), count=1)
    assert count == 1
    stream = StreamObject()
    stream.set_data(content)
    page.replace_contents(stream)
    writer.write(inputs.output_path)
    with pytest.raises(RenderValidationError):
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label="shard")


def test_turned_text_in_a_fallback_row_keeps_its_size_and_box(tmp_path):
    design = shutil.copytree(SEAL, tmp_path / "seal")
    data = json.loads((design / "style.json").read_text())
    tick = {"key": "tick", "kind": "text", "box": [0, 0, 3, 3], "angle": 90}
    tick |= {"pivot": [1.5, 1.5], "text": "I", "style": "tick"}
    mark = {"key": "mark", "kind": "stack", "width": 3, "height": 3}
    mark["stack"] = {"direction": "layers", "children": [tick]}
    data["template"]["styles"]["tick"] = {"family": "Helvetica", "size_pt": 6.5, "color": "#222222"}
    sheet = data["template"]["documents"]["shard"]["first"]["elements"][-1]
    lines = sheet["stack"]["children"][-1]
    lines["stack"]["lines"]["after"] = mark
    (design / "style.json").write_text(json.dumps(data))
    inputs = inputs_for(tmp_path, str(design), "shard", payload_size=120)

    (page,) = plan_document(build_document_surface(inputs), inputs).page_plans

    ticks = [plan.layout for plan in page.plans if plan.component_id.endswith("tick")]
    assert len(ticks) >= 3
    for layout in ticks:
        assert layout.font_size_pt == 6.5
        assert (layout.rect.width_mm, layout.rect.height_mm) == pytest.approx((3, 3))
    # A row is as high as the mark and its padding.
    assert ticks[1].rect.y_mm - ticks[0].rect.y_mm == pytest.approx(3 + 2 * 0.5113)
