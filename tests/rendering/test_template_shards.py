"""Template shards preserve their printed content and geometry."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import replace
from itertools import groupby

import pytest
from pypdf import PdfReader
from scripts import render_visual_baselines as baselines

from ethernity.config.paths import DESIGNS_RESOURCE_ROOT
from ethernity.core.bounds import MAX_SHARD_CBOR_BYTES
from ethernity.crypto.sharding import MAX_SHARES
from ethernity.encoding.framing import encode_frame
from ethernity.qr.scan import scan_qr_payloads
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.checks import extract_pdf_text
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf.layout_report import build_direct_layout_report
from ethernity.render.types import DocumentOrigin, FallbackSection, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import (
    changed_design,
    document,
    lay_out_document,
    layout_faults,
    lines_of,
    sample_document,
    shard_layouts,
)
from tests.support.samples import (
    A4,
    A5,
    DESIGNS,
    LETTER,
    PAPERS,
    SHARD_KINDS,
    every_document,
    paper_id,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


def _codes_on_whole_pages(path):
    """Read the codes from pictures of the finished pages, or skip the rest without Poppler."""
    if shutil.which("pdftoppm") is None:
        pytest.skip("pdftoppm not found")
    codes, skipped = baselines.scan_composited_pdf_qr_payloads(path)
    assert skipped is None
    return codes


@pytest.mark.parametrize("design,kind,size", every_document(kinds=SHARD_KINDS, papers=PAPERS))
def test_maximum_shard_is_one_page_with_one_decodable_qr(tmp_path, design, kind, size):
    case = baselines.VisualBaselineCase(design, kind, size.name)
    inputs = sample_document(tmp_path / "largest.pdf", design, kind, size)
    frame = replace(inputs.frames[0], data=b"s" * MAX_SHARD_CBOR_BYTES)
    inputs = replace(
        inputs,
        frames=(frame,),
        fallback_sections=(FallbackSection("SHARD PAYLOAD", frame),),
        shard=ShardPosition(index=MAX_SHARES, total=MAX_SHARES, threshold=200),
    )
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label=case.case_id)
    assert result.document_summary is not None
    assert result.fallback_summary is not None
    assert result.fallback_summary == result.document_summary.fallback_summary
    assert result.document_summary.page_count == 1
    assert result.document_summary.physical_qr_count == 1
    reader = PdfReader(inputs.output_path)
    assert len(reader.pages) == 1
    assert result.layout_report is not None
    assert layout_faults(result.layout_report) == []
    (page,) = result.layout_report.pages
    components = page.components
    constraints = page.separation_constraints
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
    if size == A5 and design in ("ledger", "maritime"):
        title = next(c for c in components if c.component_id.endswith("-fallback-0-title"))
        row = next(c for c in components if c.component_id.endswith("-fallback-1-words"))
        assert title.rect.height_mm > row.rect.height_mm
        assert title.rect.bottom_mm <= row.rect.y_mm + 1e-6
    if (design, kind, size) in PANEL_LAYOUTS:
        _check_fallback_panel(tmp_path, case, inputs, page)
    assert _codes_on_whole_pages(inputs.output_path) == (encode_frame(frame),)


def _fallback_panel(case, page):
    """Return the place of the panel behind the lines: as wide as the page has it, and low."""
    interior = [
        c.rect.width_mm
        for c in page.components
        if c.component_type in {"panel", "rule"} and c.rect.width_mm < page.rect.width_mm - 2.0
    ]
    assert interior
    (panel,) = (
        c.rect
        for c in page.components
        if c.component_type == "panel"
        and baselines.is_fallback_component(case, c.component_id, "panel")
    )
    assert panel.width_mm >= max(interior) - 1.0
    assert panel.x_mm - page.rect.x_mm == pytest.approx(
        page.rect.right_mm - panel.right_mm, abs=1.0
    )
    assert panel.bottom_mm >= page.rect.y_mm + page.rect.height_mm * 0.8
    return panel


def _columns_of_full_lines(case, page):
    """Return the words of the lines, column by column. Each line but the last fills its room."""
    lines = [
        c
        for c in page.components
        if baselines.is_fallback_component(case, c.component_id, "payload")
        and c.used_rect is not None
    ]
    lines.sort(key=lambda line: (round(line.rect.x_mm, 2), line.rect.y_mm))
    columns = [list(found) for _, found in groupby(lines, lambda line: round(line.rect.x_mm, 2))]
    assert columns
    for column in columns:
        for line in column[:-1] or column:
            assert line.used_rect.width_mm >= line.rect.width_mm * 0.78
    return columns


PANEL_LAYOUTS = {case.values for case in shard_layouts((A4, LETTER))}


def _check_fallback_panel(tmp_path, case, inputs, largest_page):
    """Compare the largest sheet with an unlabeled, short fallback on the same layout."""
    small = document(tmp_path, case.design, case.doc_type, paper=inputs.paper)
    small = replace(small, fallback_sections=(FallbackSection(None, small.frames[0]),))
    layout = build_direct_layout_report(lay_out_document(small).plan.page_plans)
    (small_page,) = layout.pages
    small_panel, largest_panel = (
        _fallback_panel(case, page) for page in (small_page, largest_page)
    )
    assert small_panel.x_mm == pytest.approx(largest_panel.x_mm, abs=0.1)
    assert small_panel.width_mm == pytest.approx(largest_panel.width_mm, abs=0.1)
    assert small_panel.bottom_mm == pytest.approx(largest_panel.bottom_mm, abs=0.1)
    assert small_panel.height_mm <= largest_panel.height_mm

    (column,) = _columns_of_full_lines(case, small_page)
    assert column[0].rect.width_mm >= small_panel.width_mm * 0.75
    assert len(_columns_of_full_lines(case, largest_page)) <= 2


def test_compact_layout_of_a_design_fills_larger_paper(tmp_path):
    """A design outside the package can choose its compact layout for every paper."""
    design = "archive"
    shutil.copytree(DESIGNS_RESOURCE_ROOT / "_shared", tmp_path / "_shared")
    outside = shutil.copytree(DESIGNS_RESOURCE_ROOT / design, tmp_path / design)
    style = json.loads((outside / "style.json").read_text())
    style["compact_layout"] |= {"below_width_mm": 230, "below_height_mm": 300}
    (outside / "style.json").write_text(json.dumps(style))

    def longest_line(size):
        inputs = document(tmp_path, str(outside), "shard", paper=size, payload_size=900)
        plan = lay_out_document(inputs).plan
        assert load_page_template(outside, size).reference_size == (148, 210)
        (page,) = plan.page_plans
        assert not build_direct_layout_report(plan.page_plans).overflow
        return max(len(line.words.lines[0].text) for line in lines_of(page.plans))

    on_a5, on_a4, on_letter = (longest_line(size) for size in (A5, A4, LETTER))

    # A line has groups of four letters: six groups more on A4, and seven on Letter.
    assert (on_a4 - on_a5, on_letter - on_a5) == (30, 35)


def _code_and_lines(page):
    placed = [
        (part.component_id, part.rect, getattr(part, "font_size_pt", None))
        for part in page.components
        if re.search(r"qr-image$|-(number|words)$", part.component_id)
    ]
    assert sum(name.endswith("qr-image") for name, _, _ in placed) == 1
    assert len(placed) > 5
    return placed


def _reissued(inputs, origin):
    inputs = replace(inputs, origin=DocumentOrigin(origin))
    result = render_frames_to_pdf(inputs)
    assert result.document_summary is not None and result.document_summary.page_count == 1
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="reissued sheet")
    text = " ".join(PdfReader(inputs.output_path).pages[0].extract_text().split())
    assert ("rebuilt backup" if origin == "rebuilt_backup" else "replacement") in text.lower()
    assert "shard" in text.lower()
    assert result.layout_report is not None
    return result.layout_report.pages[0], text


@pytest.mark.parametrize("design,kind,size", every_document(kinds=SHARD_KINDS, papers=(A5,)))
def test_rebuilt_shard_captions_fit(tmp_path, design, kind, size):
    _reissued(document(tmp_path, design, kind, paper=size), "rebuilt_backup")


# The A4 security copy test renders a threshold-one replacement with a real shard.
@pytest.mark.parametrize("design,kind,size", every_document(kinds=SHARD_KINDS, papers=(A5,)))
def test_one_shard_replacement_captions_fit(tmp_path, design, kind, size):
    inputs = document(tmp_path, design, kind, paper=size, payload_size=120)
    inputs = replace(inputs, shard=ShardPosition(index=3, total=3, threshold=1))
    _reissued(inputs, "replacement_recovery")


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("kind", SHARD_KINDS)
@pytest.mark.parametrize(
    "size,position,needed",
    [
        pytest.param(
            A4, ShardPosition(index=1, total=3, threshold=2), "any 2 of the 3 shards", id="ordinary"
        ),
        *(
            pytest.param(
                size,
                ShardPosition(index=255, total=255, threshold=255),
                "all 255 shards",
                id=f"widest-{size.name}",
            )
            for size in PAPERS
        ),
    ],
)
def test_replacement_warning_and_quorum_fit_beside_the_original_codes(
    printed_sample, tmp_path, design, kind, size, position, needed
):
    sample = printed_sample(design, kind, size)
    assert "older shard" not in " ".join(sample.texts[0].lower().split())
    inputs = replace(sample.inputs, output_path=tmp_path / "replacement.pdf", shard=position)
    replacement, text = _reissued(inputs, "replacement_recovery")
    tested = "restored" if kind == "shard" else "recovered the signing key"
    warning = (
        f"Do not destroy any older shard until you have {tested} once "
        "with the shards you will keep."
    )
    assert text.count(warning) == 1
    # The signing sheet of Sentinel prints a separate count in place of prose.
    assert re.search(rf"\b{position.index} (?:/|of) {position.total}\b", text.lower())
    if design == "sentinel" and kind == "signing_key_shard" and size != A5:
        assert f"needed: {position.threshold} of {position.total} shards" in text.lower()
    else:
        assert needed in text.lower()
    assert not replacement.overflow_component_ids
    assert _code_and_lines(replacement) == _code_and_lines(sample.result.layout_report.pages[0])


def test_warning_on_a_small_forge_sheet_stands_clear_of_the_typed_lines(tmp_path):
    inputs = sample_document(tmp_path / "sheet.pdf", "forge", "shard", A5)
    inputs = replace(inputs, shard=ShardPosition(index=200, total=255, threshold=128))
    page, _ = _reissued(inputs, "replacement_recovery")
    parts = {part.component_id.split("-0-")[-1]: part for part in page.components}
    warning, code = parts["replacement-warning"], parts["sheet-qr-image"]
    assert warning.font_size_pt is not None
    height = len(warning.text_lines) * warning.font_size_pt * 25.4 / 72 * 1.2
    # The typed lines can start right below the code.
    assert warning.rect.y_mm + height <= code.rect.bottom_mm - 1


@pytest.mark.parametrize(
    "index,total,threshold,needed",
    ((4, 5, 3, "any 3 of the 5 shards"), (2, 2, 1, "any one of the 2 shards")),
)
@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
def test_signing_sheet_instructions_and_specs_use_actual_quorum(
    tmp_path, index, total, threshold, needed, size
):
    inputs = document(tmp_path, "forge", "signing_key_shard", paper=size)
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
    def change_shard(document):
        elements = document["first"]["elements"]
        change(next(element for element in elements if element["key"] == "sheet"))

    inputs = document(tmp_path, "archive", "shard")
    changed_design(monkeypatch, "archive", "shard", change_shard)
    with pytest.raises(ValueError, match=error):
        lay_out_document(inputs)
