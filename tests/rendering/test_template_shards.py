"""Template shards preserve their printed content and geometry."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from functools import cache

import pytest
from pypdf import PdfReader
from scripts import render_visual_baselines as baselines

from ethernity.config.paths import DESIGNS_RESOURCE_ROOT
from ethernity.core.bounds import MAX_SHARD_CBOR_BYTES
from ethernity.encoding.framing import encode_frame
from ethernity.page_sizes import PaperSize
from ethernity.qr.scan import scan_qr_payloads
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.checks import extract_pdf_text
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf import engine
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.layout_report import build_direct_layout_report
from ethernity.render.template import Template
from ethernity.render.types import DocumentOrigin, FallbackSection, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import inputs_for, lines_of
from tests.support.samples import (
    A4,
    A5,
    DESIGNS,
    LETTER,
    OWN_PAPER,
    SHARD_KINDS,
    SHARED_PAPER,
    paper_id,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


@pytest.fixture(scope="module")
def rendered_shard(tmp_path_factory):
    """Share unchanged shard PDFs within this matrix; callers only inspect them."""
    directory = tmp_path_factory.mktemp("shard-matrix")

    @cache
    def render(design, kind, size, payload_size=900):
        case = baselines.VisualBaselineCase(design, kind, size.name, size)
        path = directory / f"{design}-{kind}-{size.name}-{payload_size}.pdf"
        inputs = baselines.build_sample_inputs(case, path)
        frame = replace(inputs.frames[0], data=b"s" * payload_size)
        inputs = replace(
            inputs, frames=(frame,), fallback_sections=(FallbackSection("SHARD PAYLOAD", frame),)
        )
        return inputs, render_frames_to_pdf(inputs)

    return render


def _shard_cases():
    for design in list_design_definitions().values():
        for kind in SHARD_KINDS:
            support = design.page_support_for(kind)
            minimum = PaperSize(
                "DECLARED_MINIMUM",
                "Declared minimum",
                support.minimum_width_mm,
                support.minimum_height_mm,
            )
            seen = set()
            for size in (A4, LETTER, SHARED_PAPER, A5, minimum):
                geometry = (size.width_mm, size.height_mm)
                if geometry not in seen:
                    seen.add(geometry)
                    yield pytest.param(
                        design.name, kind, size, id=f"{size.name}-{kind}-{design.name}"
                    )


@pytest.mark.parametrize("design,kind,size", tuple(_shard_cases()))
def test_maximum_shard_is_one_page_with_one_decodable_qr(rendered_shard, design, kind, size):
    case = baselines.VisualBaselineCase(design, kind, size.name, size)
    inputs, result = rendered_shard(design, kind, size, MAX_SHARD_CBOR_BYTES)
    frame = inputs.frames[0]
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label=case.case_id)
    assert result.fallback_summary is not None
    assert result.fallback_summary == result.document_summary.fallback_summary
    assert result.document_summary.page_count == 1
    assert result.document_summary.physical_qr_count == 1
    reader = PdfReader(inputs.output_path)
    assert len(reader.pages) == 1
    assert result.layout_report is not None
    assert not result.layout_report.overflow
    components = tuple(c for page in result.layout_report.pages for c in page.components)
    constraints = tuple(
        c for page in result.layout_report.pages for c in page.separation_constraints
    )
    assert constraints and all(c.satisfied for c in constraints)
    complete, overlaps = baselines.find_content_overlaps(components)
    assert complete and not overlaps
    sizes = [c.font_size_pt for c in components if c.font_size_pt is not None]
    assert min(sizes) >= baselines.MINIMUM_TEXT_FONT_SIZE_PT
    if baselines.requires_manual_fallback_line_numbers(case):
        numbers = [
            c.font_size_pt
            for c in components
            if c.font_size_pt is not None
            and baselines.is_manual_fallback_line_number_component(case, c.component_id)
        ]
        assert (
            numbers and min(numbers) >= baselines.MINIMUM_MANUAL_FALLBACK_LINE_NUMBER_FONT_SIZE_PT
        )
    qr_sizes = [
        min(c.rect.width_mm, c.rect.height_mm)
        for c in components
        if c.component_type == "image"
        and "qr" in c.component_id.lower()
        and "image" in c.component_id.lower()
    ]
    assert qr_sizes and min(qr_sizes) >= baselines.MINIMUM_QR_IMAGE_SIZE_MM
    assert scan_qr_payloads((inputs.output_path,)) == [encode_frame(frame)]


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="pdftoppm not found")
@pytest.mark.parametrize("design,kind,size", tuple(_shard_cases()))
def test_code_of_a_maximum_shard_is_read_from_its_whole_page(rendered_shard, design, kind, size):
    inputs, _ = rendered_shard(design, kind, size, MAX_SHARD_CBOR_BYTES)

    composited, skipped = baselines.scan_composited_pdf_qr_payloads(inputs.output_path)

    assert skipped is None
    assert composited == (encode_frame(inputs.frames[0]),)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("kind", SHARD_KINDS)
@pytest.mark.parametrize("size", (A4, LETTER, OWN_PAPER), ids=paper_id)
def test_shard_fallback_panel_is_full_width_and_bottom_anchored(rendered_shard, design, kind, size):
    case = baselines.VisualBaselineCase(design, kind, size.name, size)

    def fallback_container(result):
        assert result.layout_report is not None
        assert len(result.layout_report.pages) == 1
        page = result.layout_report.pages[0]
        interior = [
            c.rect.width_mm
            for c in page.components
            if c.component_type in {"panel", "rule"} and c.rect.width_mm < page.rect.width_mm - 2.0
        ]
        assert interior
        panels = [
            c.rect
            for c in page.components
            if c.component_type == "panel"
            and baselines.is_fallback_component(case, c.component_id, "panel")
        ]
        assert len(panels) == 1
        panel = panels[0]
        assert panel.width_mm >= max(interior) - 1.0
        assert panel.x_mm - page.rect.x_mm == pytest.approx(
            page.rect.right_mm - panel.right_mm, abs=1.0
        )
        assert panel.bottom_mm >= page.rect.y_mm + page.rect.height_mm * 0.8
        return panel

    _, normal = rendered_shard(design, kind, size)
    _, maximum = rendered_shard(design, kind, size, MAX_SHARD_CBOR_BYTES)
    normal_panel, maximum_panel = fallback_container(normal), fallback_container(maximum)
    assert normal_panel.x_mm == pytest.approx(maximum_panel.x_mm, abs=0.1)
    assert normal_panel.width_mm == pytest.approx(maximum_panel.width_mm, abs=0.1)
    assert normal_panel.bottom_mm == pytest.approx(maximum_panel.bottom_mm, abs=0.1)
    assert normal_panel.height_mm <= maximum_panel.height_mm


@pytest.mark.parametrize("design", DESIGNS)
def test_compact_layout_of_a_design_fills_larger_paper(tmp_path, design):
    """A design outside the package can choose its compact layout for every paper."""
    shutil.copytree(DESIGNS_RESOURCE_ROOT / "_shared", tmp_path / "_shared")
    outside = shutil.copytree(DESIGNS_RESOURCE_ROOT / design, tmp_path / design)
    style = json.loads((outside / "style.json").read_text())
    style["compact_layout"] |= {"below_width_mm": 230, "below_height_mm": 300}
    (outside / "style.json").write_text(json.dumps(style))

    def longest_line(size):
        inputs = inputs_for(tmp_path, str(outside), "shard", size=size, payload_size=900)
        plan = plan_document(build_document_surface(inputs), inputs)
        assert load_page_template(outside, size).reference_size == (148, 210)
        (page,) = plan.page_plans
        assert not build_direct_layout_report(plan.page_plans).overflow
        return max(len(line.words.lines[0].text) for line in lines_of(page.plans))

    on_a5, on_a4, on_letter = (longest_line(size) for size in (A5, A4, LETTER))

    # A line has groups of four letters: six groups more on A4, and seven on Letter.
    assert (on_a4 - on_a5, on_letter - on_a5) == (30, 35)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("kind", SHARD_KINDS)
@pytest.mark.parametrize(
    ("origin", "payload_size", "shard"),
    (
        ("rebuilt_backup", 400, ShardPosition(index=1, total=3, threshold=2)),
        ("replacement_recovery", 400, ShardPosition(index=1, total=3, threshold=2)),
        ("replacement_recovery", 120, ShardPosition(index=3, total=3, threshold=1)),
        ("replacement_recovery", 120, ShardPosition(index=3, total=3, threshold=2)),
        ("replacement_recovery", 120, ShardPosition(index=255, total=255, threshold=255)),
    ),
    ids=(
        "rebuilt",
        "replacement",
        "replacement-one-needed",
        "replacement-two-needed",
        "replacement-all-255-needed",
    ),
)
@pytest.mark.parametrize("size", (A4, LETTER, A5), ids=paper_id)
def test_reissued_shard_captions_fit_and_preserve_origin(
    tmp_path, design, kind, origin, payload_size, shard, size
):
    inputs = inputs_for(tmp_path, design, kind, size=size, payload_size=payload_size)
    inputs = replace(inputs, origin=DocumentOrigin(kind=origin), shard=shard)
    result = render_frames_to_pdf(inputs)
    assert result.document_summary.page_count == 1
    validate_rendered_pdf_document(
        inputs=inputs,
        result=result,
        document_label="reissued sheet",
    )
    text = extract_pdf_text(PdfReader(inputs.output_path)).lower()
    assert ("rebuilt backup" if origin == "rebuilt_backup" else "replacement") in text
    assert "shard" in text


@pytest.mark.parametrize(
    "index,total,threshold,needed",
    ((4, 5, 3, "any 3 of the 5 shards"), (2, 2, 1, "any one of the 2 shards")),
)
@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
def test_signing_sheet_instructions_and_specs_use_actual_quorum(
    tmp_path, index, total, threshold, needed, size
):
    inputs = inputs_for(tmp_path, "forge", "signing_key_shard", size=size)
    inputs = replace(inputs, shard=ShardPosition(index=index, total=total, threshold=threshold))
    render_frames_to_pdf(inputs)
    text = " ".join(extract_pdf_text(PdfReader(inputs.output_path)).lower().split())
    assert f"shard {index} of {total}" in text
    assert f"you can recover it with {needed}" in text
    assert "shard 1 of 3" not in text
    assert "threshold: 2 of 3" not in text
    if threshold == 1:
        assert "this shard alone can recover the signing key" in text
        assert "this shard alone cannot recover" not in text


def _too_short(sheet):
    sheet["box"] = (0, 53, 210, 110)


def _without_rows(sheet):
    sheet["stack"]["children"] = sheet["stack"]["children"][:1]


def _stack_with_lines(element):
    stack = element.get("stack") or {}
    if stack.get("lines"):
        return stack
    found = (_stack_with_lines(child) for child in stack.get("children", ()))
    return next((stack for stack in found if stack), None)


def _rows_of_its_own(sheet):
    stack = _stack_with_lines(sheet)
    stack["lines"] = None
    stack["rows"] = {"row": {"key": "row", "kind": "panel", "height": 4}}


def _too_narrow(sheet):
    sheet["box"] = (0, 53, 38, 215)


def _without_a_code(sheet):
    sheet["stack"]["children"] = sheet["stack"]["children"][1:]


# What is said of a sheet with the columns of its smallest size too narrow for four letters.
_NO_GROUP = "has no room for one group of a fallback line"


@pytest.mark.parametrize(
    ("change", "error"),
    (
        (_too_short, "p1-lines: the fallback text does not fit its room of 182.0 x .* mm"),
        (_too_narrow, f"p1-lines: a row 3.0 mm wide {_NO_GROUP} at 6.5 pt"),
        (_without_rows, "p1: this page has no stack that takes rows"),
        (_rows_of_its_own, "p1-lines: a sheet prints its text in a stack with lines"),
        (_without_a_code, "paper A4 .*: the document has 1 QR codes and its pages show 0"),
    ),
)
def test_sheet_without_room_for_its_fallback_text_is_refused(tmp_path, monkeypatch, change, error):
    inputs = inputs_for(tmp_path, "archive", "shard")
    data = load_page_template("archive", inputs.page_size).model_dump()
    document = data["documents"][data["documents"]["shard"].get("use", "shard")]
    change(next(element for element in document["first"]["elements"] if element["key"] == "sheet"))
    template = Template.model_validate_json(json.dumps(data))
    monkeypatch.setattr(engine, "load_page_template", lambda *_: template)
    with pytest.raises(ValueError, match=error):
        plan_document(build_document_surface(inputs), inputs)
