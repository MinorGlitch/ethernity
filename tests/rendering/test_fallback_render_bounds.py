"""Each design prints its fallback sections in lines that are long enough for the format."""

import math

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.layout_report import build_direct_layout_report
from tests.rendering.fallback_lines import characters_in, characters_of, long_recovery
from tests.support.samples import RECOVERY_DESIGNS, RECOVERY_PAPERS

LARGEST_MAIN_FRAME = Frame(
    version=VERSION,
    frame_type=FrameType.MAIN_DOCUMENT,
    doc_id=b"\x00" * DOC_ID_LEN,
    index=0,
    total=1,
    data=b"\x00" * MAX_MAIN_FRAME_DATA_BYTES,
)


@pytest.mark.parametrize("paper", RECOVERY_PAPERS)
@pytest.mark.parametrize("design", RECOVERY_DESIGNS)
def test_every_recovery_design_prints_its_sections_in_lines_long_enough(design, paper):
    shortest = math.ceil(characters_of(len(encode_frame(LARGEST_MAIN_FRAME))) / MAX_FALLBACK_LINES)
    inputs = long_recovery(design, paper)

    # This is the plan that the renderer paints and reports, without the painting.
    surface = build_document_surface(inputs)
    try:
        plan = plan_document(surface, inputs)
    finally:
        surface.close()

    assert not build_direct_layout_report(plan.page_plans).overflow
    assert plan.fallback_summary is not None
    lines = iter(plan.fallback_summary.emitted_fallback_lines)
    for section in inputs.fallback_sections or ():
        remaining = characters_of(len(encode_frame(section.frame)))
        while remaining > 0:
            held = characters_in(next(lines))
            assert held <= remaining
            remaining -= held
            assert remaining == 0 or held >= shortest
    assert next(lines, None) is None
