import json
import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader
from scripts import render_visual_baselines as baselines

from ethernity.encoding.framing import FrameType
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.checks import validate_fallback_text_in_pdf
from ethernity.render.types import (
    ComponentLayout,
    FallbackSection,
    RenderInputs,
    RenderRect,
    RenderResult,
)
from tests.support.documents import sample_document
from tests.support.samples import (
    A4,
    A5,
    DESIGNS,
    LETTER,
    RECOVERY_DESIGNS,
    SHARD_KINDS,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


MAIN = baselines.VisualBaselineCase("forge", "main")
GUIDE = baselines.VisualBaselineCase("forge", "recovery")
SHARD = baselines.VisualBaselineCase("archive", "shard")
SIGNING = baselines.VisualBaselineCase("sentinel", "signing_key_shard")


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="pdftoppm not found")
def test_composited_scan_preserves_cli_png_pixels_and_payload_order(
    tmp_path, monkeypatch, printed_sample
):
    sample = printed_sample("forge", "kit", A5)
    assert (
        baselines.main(
            [
                "--output-dir",
                str(tmp_path),
                "--design",
                "forge",
                "--doc-type",
                "kit",
                "--paper-size",
                "A5",
                "--rasterize",
                "always",
                "--raster-dpi",
                "200",
            ]
        )
        == 0
    )
    manifest = json.loads((tmp_path / baselines.MANIFEST_NAME).read_text())
    (case,) = manifest["cases"]
    (render,) = case["renders"]
    reference = render["png_paths"]
    assert len(reference) > 1

    scanned_pages = []
    scan_page = baselines._scan_page_in_reading_order

    def compare_page(path, *, dpi):
        with (
            Image.open(path) as actual,
            Image.open(tmp_path / reference[len(scanned_pages)]) as expected,
        ):
            assert actual.mode == expected.mode
            assert actual.size == expected.size
            assert actual.tobytes() == expected.tobytes()
        scanned_pages.append(path)
        return scan_page(path, dpi=dpi)

    monkeypatch.setattr(baselines, "_scan_page_in_reading_order", compare_page)
    payloads, skipped = baselines.scan_composited_pdf_qr_payloads(tmp_path / render["pdf_path"])
    assert skipped is None
    assert len(scanned_pages) == len(reference)
    assert payloads == baselines.expected_physical_qr_payloads(
        sample.inputs, sample.result.document_summary
    )


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("kind", SHARD_KINDS)
def test_unlabeled_shard_payload_can_be_read_back(tmp_path, design, kind):
    inputs = sample_document(tmp_path / "unlabeled.pdf", design, kind)
    sections = (FallbackSection(label=None, frame=inputs.frames[0]),)
    result = render_frames_to_pdf(replace(inputs, fallback_sections=sections))
    reader = PdfReader(inputs.output_path)
    assert len(reader.pages) == 1
    validate_fallback_text_in_pdf(
        document_label=kind,
        reader=reader,
        fallback_sections=sections,
        fallback_summary=result.fallback_summary,
    )


@pytest.mark.parametrize("kind", SHARD_KINDS)
def test_ambiguous_shard_inputs_fail_before_layout(tmp_path, kind):
    inputs = sample_document(tmp_path / "shard.pdf", "forge", kind)
    (section,) = inputs.fallback_sections
    altered = replace(section.frame, data=section.frame.data + b"x")
    wrong = replace(section.frame, frame_type=FrameType.MAIN_DOCUMENT)

    with pytest.raises(ValueError, match="exactly one fallback section"):
        render_frames_to_pdf(replace(inputs, fallback_sections=(section, section)))
    with pytest.raises(ValueError, match="must match its QR frame"):
        render_frames_to_pdf(replace(inputs, fallback_sections=(replace(section, frame=altered),)))
    with pytest.raises(ValueError, match="KEY_DOCUMENT frame"):
        render_frames_to_pdf(
            replace(inputs, frames=(wrong,), fallback_sections=(replace(section, frame=wrong),))
        )
    with pytest.raises(ValueError, match="QR payload must encode its shard frame"):
        render_frames_to_pdf(replace(inputs, qr_payloads=(b"UNRELATED",)))


def test_reports_list_each_requested_document_in_order(tmp_path):
    cases = (MAIN, GUIDE, SHARD, SIGNING)
    report = baselines.render_visual_baselines(
        tmp_path, cases=cases, rasterize="never", renderer=_fake_pdf_renderer, require_checks=False
    )
    saved = json.loads((tmp_path / baselines.MANIFEST_NAME).read_text())
    assert [row["case_id"] for row in saved["cases"]] == [case.case_id for case in cases]
    assert report.schema_version == 10
    assert "not pixel-perfect" in report.visual_review_note
    assert "existing render style" in report.visual_review_note
    assert saved["visual_review_note"] == report.visual_review_note


@pytest.mark.parametrize(
    "case,error,reason",
    [
        (baselines.VisualBaselineCase("archive", "kit_index"), ValueError, "does not support"),
        (MAIN, RuntimeError, "layout report is missing"),
        (GUIDE, RuntimeError, "rendered document summary is missing"),
    ],
)
def test_default_checks_reject_incomplete_renders(tmp_path, case, error, reason):
    with pytest.raises(error, match=reason):
        baselines.render_visual_baselines(
            tmp_path, cases=(case,), rasterize="never", renderer=_fake_pdf_renderer
        )


def test_lines_without_a_number_style_are_not_taken_for_numbered(monkeypatch, request):
    case = baselines.VisualBaselineCase("forge", "shard", "LETTER")
    numbered = baselines.load_page_template(case.design, LETTER)
    plain = type(numbered).model_validate(_without_number_styles(numbered.model_dump()))
    baselines._fallback_holders.cache_clear()
    request.addfinalizer(baselines._fallback_holders.cache_clear)
    monkeypatch.setattr(baselines, "load_page_template", lambda *args, **kwargs: plain)
    assert not baselines.requires_manual_fallback_line_numbers(case)
    assert not baselines.is_manual_fallback_line_number_component(case, "p1-fallback-3-number")


def test_manual_line_numbers_are_distinct_from_payload_and_title():
    assert baselines.is_manual_fallback_line_number_component(SHARD, "p1-fallback-1-number")
    assert baselines.is_manual_fallback_line_number_component(GUIDE, "p2-fallback-0-3-0-number")
    assert baselines.is_fallback_component(SHARD, "p1-fallback-1-words", "payload")
    assert not baselines.is_fallback_component(GUIDE, "p2-fallback-0-3-0-number", "payload")
    assert not baselines.is_manual_fallback_line_number_component(SHARD, "p1-fallback-0-title")


@pytest.mark.parametrize(
    "case,text,number,error",
    [
        (MAIN, 5.99, None, "text font floor failed"),
        (GUIDE, 6, None, "line-number size is missing"),
        (GUIDE, 6, 6.49, "line-number font floor failed"),
    ],
)
def test_typography_floor(case, text, number, error):
    rendered = SimpleNamespace(
        layout_component_count=1,
        minimum_font_size_pt=text,
        minimum_manual_fallback_line_number_font_size_pt=number,
    )
    with pytest.raises(RuntimeError, match=error):
        baselines.validate_typography_floor(case, rendered)


@pytest.mark.parametrize(
    "fault,reason",
    [
        ({"layout_overflow": True}, "layout overflow"),
        ({"separation_constraints_satisfied": False}, "separation constraint"),
        ({"layout_overflow": None, "layout_component_count": 0}, "layout report is missing"),
        (
            {"separation_constraint_count": 0, "separation_constraints_satisfied": None},
            "separation checks are missing",
        ),
        ({"content_overlap_check_complete": False}, "content-overlap measurements are incomplete"),
        (
            {
                "content_overlap_count": 1,
                "content_overlap_pairs": ("heading (text) intersects qr (image)",),
            },
            "content overlap detected",
        ),
    ],
)
def test_bad_layout_blocks_publication(tmp_path, monkeypatch, fault, reason):
    rendered = SimpleNamespace(
        layout_overflow=False,
        layout_component_count=2,
        separation_constraint_count=1,
        separation_constraints_satisfied=True,
        content_overlap_check_complete=True,
        content_overlap_count=0,
        content_overlap_pairs=(),
    )
    vars(rendered).update(fault)
    monkeypatch.setattr(baselines, "render_baseline", lambda *args, **kwargs: rendered)
    with pytest.raises(RuntimeError, match=reason):
        baselines.render_visual_baselines(tmp_path, cases=(MAIN,), rasterize="never")


def test_overlap_is_page_local_and_excludes_compound_images():
    top = RenderRect(0, 0, 10, 10)
    middle = RenderRect(5, 5, 10, 10)
    bottom = RenderRect(12, 12, 10, 10)
    title = ComponentLayout(component_id="heading", component_type="text", rect=top, used_rect=top)
    caption = replace(title, component_id="caption", rect=middle, used_rect=middle)
    qr = ComponentLayout(component_id="qr-image", component_type="image", rect=bottom)
    frame = replace(qr, component_id="qr-frame")
    complete, overlaps = baselines.find_content_overlaps((title, caption, qr, frame))
    assert complete and len(overlaps) == 3
    assert not any("qr-image" in item and "qr-frame" in item for item in overlaps)
    pages = tuple(SimpleNamespace(page_number=n, components=(title,)) for n in (1, 2))
    assert baselines.find_layout_content_overlaps(pages) == (True, ())
    for invalid in (replace(title, used_rect=None), replace(title, component_type=None)):
        assert baselines.find_content_overlaps((invalid,)) == (False, ())


def test_pages_must_have_measured_labels():
    missing = SimpleNamespace(numbered_page_count=None, all_pages_numbered=None, page_count=2)
    incomplete = SimpleNamespace(numbered_page_count=1, all_pages_numbered=False, page_count=2)
    with pytest.raises(RuntimeError, match="page-number measurements are missing"):
        baselines.validate_page_labels(MAIN, missing)
    with pytest.raises(RuntimeError, match="page-label coverage mismatch"):
        baselines.validate_page_labels(MAIN, incomplete)


def test_shards_require_one_page_and_one_physical_qr():
    with pytest.raises(RuntimeError, match="single-page shard requirement failed"):
        baselines.validate_single_page_documents(
            SHARD, SimpleNamespace(page_count=2, expected_qr_count=2)
        )
    with pytest.raises(RuntimeError, match="single-QR shard requirement failed"):
        baselines.validate_single_page_documents(
            SIGNING, SimpleNamespace(page_count=1, expected_qr_count=2)
        )


def test_only_absent_poppler_can_be_skipped_on_portable_runs():
    missing = SimpleNamespace(
        poppler_clean=None,
        poppler_warning_count=None,
        poppler_skipped_reason="Poppler tools not found",
    )
    with pytest.raises(RuntimeError, match="Poppler result is missing"):
        baselines.validate_poppler_result(MAIN, missing, strict_external_tools=True)
    baselines.validate_poppler_result(MAIN, missing, strict_external_tools=False)
    failed = SimpleNamespace(
        poppler_clean=False, poppler_warning_count=1, poppler_skipped_reason=None
    )
    with pytest.raises(RuntimeError, match="Poppler reported"):
        baselines.validate_poppler_result(MAIN, failed, strict_external_tools=False)
    incomplete = SimpleNamespace(
        poppler_clean=True, poppler_warning_count=None, poppler_skipped_reason=None
    )
    with pytest.raises(RuntimeError, match="warning count is missing"):
        baselines.validate_poppler_result(MAIN, incomplete, strict_external_tools=False)


def test_printability_requires_embedded_whole_page_and_physical_size_results(subtests):
    valid = SimpleNamespace(
        expected_qr_count=2,
        decoded_qr_count=2,
        qr_scan_succeeded=True,
        minimum_qr_image_size_mm=baselines.MINIMUM_QR_IMAGE_SIZE_MM,
        composited_decoded_qr_count=2,
        composited_qr_scan_succeeded=True,
        composited_qr_scan_skipped_reason=None,
    )
    baselines.validate_qr_scans(MAIN, valid, strict_external_tools=True)
    for field, value, reason in (
        ("expected_qr_count", None, "QR summary is missing"),
        ("qr_scan_succeeded", None, "embedded QR payload mismatch or missing scan"),
        ("minimum_qr_image_size_mm", None, "minimum QR size is missing"),
        (
            "minimum_qr_image_size_mm",
            baselines.MINIMUM_QR_IMAGE_SIZE_MM - 0.01,
            "QR physical-size floor failed",
        ),
        ("composited_qr_scan_succeeded", False, "composited QR payload mismatch"),
        ("composited_decoded_qr_count", None, "whole-page QR scan count is missing"),
    ):
        with subtests.test(fault=reason), pytest.raises(RuntimeError, match=reason):
            baselines.validate_qr_scans(
                MAIN, SimpleNamespace(**(vars(valid) | {field: value})), strict_external_tools=True
            )

    missing = SimpleNamespace(**vars(valid))
    missing.composited_qr_scan_succeeded = None
    missing.composited_qr_scan_skipped_reason = "pdftoppm not found"
    with pytest.raises(RuntimeError, match="whole-page QR scan result is missing"):
        baselines.validate_qr_scans(MAIN, missing, strict_external_tools=True)
    baselines.validate_qr_scans(MAIN, missing, strict_external_tools=False)


def test_guide_summary_must_account_for_every_line_and_section(printed_sample, subtests):
    sample = printed_sample("forge", "recovery", A4)
    result = sample.result
    summary = result.document_summary
    valid = summary.fallback_summary
    for invalid in (
        replace(valid, fully_consumed=False),
        replace(valid, emitted_line_count=valid.emitted_line_count + 1),
        replace(valid, consumed_section_count=valid.expected_section_count - 1),
    ):
        broken = replace(
            result,
            fallback_summary=invalid,
            document_summary=replace(summary, fallback_summary=invalid),
        )
        with (
            subtests.test(summary=invalid),
            pytest.raises(RuntimeError, match="fallback summary failed"),
        ):
            baselines.validate_fallback_output(GUIDE, sample.inputs, broken)


def test_png_diagnostics_measure_deltas_and_normalize_tiny_size_drift(tmp_path):
    reference, direct = tmp_path / "reference.png", tmp_path / "direct.png"
    Image.new("RGB", (2, 2), "white").save(reference)
    Image.new("RGB", (2, 2), "cyan").save(direct)
    delta = baselines.measure_png_pair_diagnostic(tmp_path, reference, direct, page_number=1)
    assert delta.status == "measured"
    assert delta.diff_png == "diff-1.png"
    assert (tmp_path / delta.diff_png).is_file()
    assert delta.max_abs_delta == 255 and delta.mean_abs_delta > 0
    assert [region.name for region in delta.regions] == ["header", "body", "footer"]
    assert delta.regions[0].bbox_px == (0, 0, 2, 1)

    Image.new("RGB", (3, 2), "white").save(direct)
    normalized = baselines.measure_png_pair_diagnostic(tmp_path, reference, direct, page_number=1)
    assert normalized.status == "measured-normalized-size"
    assert normalized.width_px == normalized.height_px == 2
    assert normalized.max_abs_delta == 0
    assert normalized.regions[-1].bbox_px == (0, 1, 2, 2)


# The most pages that the sample recovery document of a design may take.
RECOVERY_PAGE_CEILINGS = {
    "archive": {"A4": 3, "LETTER": 4},
    "forge": {"A4": 5, "LETTER": 5},
    "ledger": {"A4": 3, "LETTER": 3},
    "maritime": {"A4": 3, "LETTER": 3},
    "sentinel": {"A4": 6, "LETTER": 6},
}


@pytest.mark.parametrize("design", RECOVERY_DESIGNS)
def test_recovery_fallback_reflows_to_measured_page_capacity(printed_sample, design: str) -> None:
    pages: dict[str, int] = {}
    longest_line: dict[str, int] = {}
    for paper in (A4, LETTER, A5):
        case = baselines.VisualBaselineCase(design, "recovery", paper.name)
        sample = printed_sample(design, "recovery", paper)
        result = sample.result
        assert result.layout_report is not None
        longest_line[paper.name] = _assert_fallback_page_occupancy(case, result)
        pages[paper.name] = len(result.layout_report.pages)

    assert pages["A4"] <= RECOVERY_PAGE_CEILINGS[design]["A4"]
    assert pages["LETTER"] <= RECOVERY_PAGE_CEILINGS[design]["LETTER"]
    assert longest_line["LETTER"] >= longest_line["A4"]
    # A line is not always shorter on A5: Forge prints one column there, and two on A4.
    assert pages["A4"] <= pages["A5"]


def _assert_fallback_page_occupancy(
    case: baselines.VisualBaselineCase, result: RenderResult
) -> int:
    """Check that the pages are filled; return the length of the longest line."""
    assert result.layout_report is not None and result.fallback_summary is not None
    payload_pages = tuple(
        tuple(
            component
            for component in page.components
            if baselines.is_fallback_component(case, component.component_id, "payload")
            and component.used_rect is not None
        )
        for page in result.layout_report.pages
    )
    payload_page_indexes = tuple(index for index, lines in enumerate(payload_pages) if lines)
    assert payload_page_indexes, case.case_id
    final_payload_page_index = payload_page_indexes[-1]
    emitted_lines = result.fallback_summary.emitted_fallback_lines
    assert sum(map(len, payload_pages)) == len(emitted_lines), case.case_id
    line_cursor = 0
    for page_index, payload_lines in enumerate(payload_pages):
        page_text = emitted_lines[line_cursor : line_cursor + len(payload_lines)]
        line_cursor += len(payload_lines)
        if payload_lines and page_index > 0 and page_index != final_payload_page_index:
            payload_bottom_mm = max(component.rect.bottom_mm for component in payload_lines)
            page_height_mm = result.layout_report.pages[page_index].rect.height_mm
            assert payload_bottom_mm / page_height_mm >= 0.75, (
                f"{case.case_id}: non-final continuation fallback rows must use page height"
            )
        if not payload_lines or page_index == final_payload_page_index:
            continue
        page_line_length = max(map(len, page_text))
        full_line_ratios = tuple(
            component.used_rect.width_mm / component.rect.width_mm
            for component, text in zip(payload_lines, page_text, strict=True)
            if len(text) == page_line_length and component.used_rect is not None
        )
        assert full_line_ratios, case.case_id
        assert min(full_line_ratios) >= 0.80, case.case_id
    assert line_cursor == len(emitted_lines), case.case_id
    return max(map(len, emitted_lines))


def _without_number_styles(node):
    """Return template data whose fallback lines are not numbered."""
    if isinstance(node, dict):
        return {
            key: None if key == "number_style" else _without_number_styles(value)
            for key, value in node.items()
        }
    if isinstance(node, (list, tuple)):
        return type(node)(_without_number_styles(value) for value in node)
    return node


def _fake_pdf_renderer(inputs: RenderInputs) -> RenderResult:
    pdf = FPDF(unit="mm", format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(text=f"{inputs.doc_type} {inputs.output_path}")
    pdf.output(str(inputs.output_path))
    return RenderResult()
