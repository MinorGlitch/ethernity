import json
import re
import shutil
import tempfile
import unittest
from dataclasses import replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from fpdf import FPDF
from PIL import Image
from pypdf import PdfReader
from scripts import render_visual_baselines as baselines

from ethernity.core.bounds import MAX_SHARD_CBOR_BYTES
from ethernity.encoding.framing import FrameType
from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.checks import (
    frame_digest,
    validate_fallback_text_in_pdf,
)
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import (
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)
from ethernity.render.recovery_meta import (
    PASSPHRASE_PRINT_MODE_JSON_PARTS,
    build_recovery_meta,
    decode_printed_passphrase,
)
from ethernity.render.types import (
    ComponentLayout,
    FallbackSection,
    FallbackSummary,
    RenderedDocumentSummary,
    RenderInputs,
    RenderRect,
    RenderResult,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

DESIGNS = tuple(list_design_definitions())
# Papers that a design may be asked to print on one day.
FUTURE_PAPERS = (
    PaperSize("LEGAL", "Legal", 215.9, 355.6),
    PaperSize("A3", "A3", 297.0, 420.0),
)
# The matrix papers: the smallest one that a design declares for a document, and the future ones.
MATRIX_PAPERS = ("MINIMUM", *(paper.name for paper in FUTURE_PAPERS))


class TestRenderVisualBaselines(unittest.TestCase):
    @unittest.skipUnless(shutil.which("pdftoppm"), "pdftoppm not found")
    def test_composited_scan_preserves_png_pixels_and_payload_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            case = baselines.VisualBaselineCase(design="forge", doc_type="kit", paper_size="A5")
            inputs = baselines.build_sample_inputs(case, root / "kit.pdf")
            result = render_frames_to_pdf(inputs)
            reference = baselines.rasterize_pdf_pages(
                inputs.output_path, root / "reference", mode="always", dpi=200
            )
            self.assertGreater(len(reference.paths), 1)
            scanned_pages = []
            scan_page = baselines._scan_page_in_reading_order

            def compare_page(path: Path, *, dpi: int) -> tuple[bytes, ...]:
                with (
                    Image.open(path) as actual,
                    Image.open(reference.paths[len(scanned_pages)]) as expected,
                ):
                    self.assertEqual(actual.mode, expected.mode)
                    self.assertEqual(actual.size, expected.size)
                    self.assertEqual(actual.tobytes(), expected.tobytes())
                scanned_pages.append(path)
                return scan_page(path, dpi=dpi)

            with mock.patch.object(baselines, "_scan_page_in_reading_order", compare_page):
                payloads, skipped = baselines.scan_composited_pdf_qr_payloads(inputs.output_path)

            self.assertIsNone(skipped)
            self.assertEqual(len(scanned_pages), len(reference.paths))
            self.assertEqual(
                payloads, baselines.expected_physical_qr_payloads(inputs, result.document_summary)
            )

    def test_discover_design_cases_uses_design_definitions(self) -> None:
        cases = baselines.discover_design_cases()

        discovered = {(case.design, case.doc_type) for case in cases}
        self.assertIn(("forge", DOC_TYPE_MAIN), discovered)
        self.assertIn(("sentinel", DOC_TYPE_KIT_INDEX), discovered)
        self.assertIn(
            ("forge", DOC_TYPE_MAIN, "LETTER"),
            {(case.design, case.doc_type, case.paper_size) for case in cases},
        )

    def test_build_sample_inputs_sets_required_recovery_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            case = baselines.VisualBaselineCase(
                design="forge",
                doc_type=DOC_TYPE_RECOVERY,
            )

            inputs = baselines.build_sample_inputs(case, Path(temp_dir) / "recovery.pdf")

        self.assertFalse(inputs.render_qr)
        self.assertTrue(inputs.render_fallback)
        self.assertIsNotNone(inputs.recovery_meta)
        self.assertEqual(len(inputs.fallback_sections), 2)

    def test_build_sample_inputs_sets_required_kit_index_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            case = baselines.VisualBaselineCase(
                design="forge",
                doc_type=DOC_TYPE_KIT_INDEX,
            )

            inputs = baselines.build_sample_inputs(case, Path(temp_dir) / "kit_index.pdf")

        self.assertEqual(inputs.frames, ())
        self.assertEqual(inputs.qr_payloads, ())
        self.assertFalse(inputs.render_qr)
        self.assertFalse(inputs.render_fallback)
        self.assertEqual(inputs.context["kit_qr_chunk_count"], 14)

    def test_every_recovery_renderer_preserves_ambiguous_long_passphrase(self) -> None:
        passphrase = ("alpha  beta\tgamma\npäss-") * 120
        part_pattern = re.compile(r'\b\d+/\d+\s+"(?:\\.|[^"\\\r\n])*"')
        cases = tuple(
            baselines.VisualBaselineCase(
                design=design.name,
                doc_type=DOC_TYPE_RECOVERY,
                paper_size=paper_size,
            )
            for design in list_design_definitions().values()
            if DOC_TYPE_RECOVERY in design.documents
            for paper_size in ("A4", "LETTER")
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for case in cases:
                with self.subTest(case_id=case.case_id):
                    output_path = (
                        root / case.design / case.paper_size.lower() / "recovery-passphrase.pdf"
                    )
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    inputs = baselines.build_sample_inputs(case, output_path)
                    recovery_meta = build_recovery_meta(
                        passphrase=passphrase,
                        quorum_threshold=None,
                        quorum_shares=None,
                        signing_pub=b"\x31" * 32,
                    )

                    result = render_frames_to_pdf(replace(inputs, recovery_meta=recovery_meta))

                    self.assertIsNotNone(result.layout_report)
                    assert result.layout_report is not None
                    self.assertFalse(result.layout_report.overflow)
                    complete, overlaps = baselines.find_layout_content_overlaps(
                        result.layout_report.pages
                    )
                    self.assertTrue(complete)
                    self.assertEqual(overlaps, ())
                    extracted_text = "\n".join(
                        page.extract_text() or "" for page in PdfReader(output_path).pages
                    )
                    printed_parts = tuple(part_pattern.findall(extracted_text))
                    self.assertGreater(len(printed_parts), 1)
                    self.assertEqual(
                        decode_printed_passphrase(
                            printed_parts,
                            print_mode=PASSPHRASE_PRINT_MODE_JSON_PARTS,
                        ),
                        passphrase,
                    )

    def test_every_shard_renderer_designates_an_unlabeled_fallback_payload_region(self) -> None:
        cases = tuple(
            baselines.VisualBaselineCase(design=design.name, doc_type=doc_type)
            for design in list_design_definitions().values()
            for doc_type in (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD)
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for case in cases:
                with self.subTest(case_id=case.case_id):
                    output_path = root / case.design / case.doc_type / "unlabeled.pdf"
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    inputs = baselines.build_sample_inputs(case, output_path)
                    frame = inputs.frames[0]
                    inputs = replace(
                        inputs,
                        fallback_sections=(FallbackSection(label=None, frame=frame),),
                    )

                    result = render_frames_to_pdf(inputs)
                    reader = PdfReader(output_path)

                    self.assertEqual(len(reader.pages), 1)
                    validate_fallback_text_in_pdf(
                        document_label=case.case_id,
                        reader=reader,
                        fallback_sections=inputs.fallback_sections or (),
                        fallback_summary=result.fallback_summary,
                    )

    def test_every_shard_renderer_rejects_ambiguous_fallback_sources(self) -> None:
        cases = tuple(
            baselines.VisualBaselineCase(design=design.name, doc_type=doc_type)
            for design in list_design_definitions().values()
            for doc_type in (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD)
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for case in cases:
                output_path = root / case.design / case.doc_type / "shard.pdf"
                output_path.parent.mkdir(parents=True, exist_ok=True)
                inputs = baselines.build_sample_inputs(case, output_path)
                section = (inputs.fallback_sections or ())[0]

                with self.subTest(case_id=case.case_id, invalid_shape="duplicate-section"):
                    with self.assertRaisesRegex(ValueError, "exactly one fallback section"):
                        render_frames_to_pdf(replace(inputs, fallback_sections=(section, section)))

                mismatched_frame = replace(section.frame, data=section.frame.data + b"x")
                with self.subTest(case_id=case.case_id, invalid_shape="mismatched-frame"):
                    with self.assertRaisesRegex(ValueError, "must match its QR frame"):
                        render_frames_to_pdf(
                            replace(
                                inputs,
                                fallback_sections=(
                                    FallbackSection(
                                        label=section.label,
                                        frame=mismatched_frame,
                                    ),
                                ),
                            )
                        )

                wrong_role_frame = replace(
                    section.frame,
                    frame_type=FrameType.MAIN_DOCUMENT,
                )
                with self.subTest(case_id=case.case_id, invalid_shape="wrong-frame-role"):
                    with self.assertRaisesRegex(ValueError, "KEY_DOCUMENT frame"):
                        render_frames_to_pdf(
                            replace(
                                inputs,
                                frames=(wrong_role_frame,),
                                fallback_sections=(
                                    FallbackSection(
                                        label=section.label,
                                        frame=wrong_role_frame,
                                    ),
                                ),
                            )
                        )

                with self.subTest(case_id=case.case_id, invalid_shape="unrelated-qr-payload"):
                    with self.assertRaisesRegex(
                        ValueError,
                        "QR payload must encode its shard frame",
                    ):
                        render_frames_to_pdf(replace(inputs, qr_payloads=(b"UNRELATED",)))

    def test_render_visual_baselines_renders_direct_documents_for_supported_cases(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            forge_case = baselines.VisualBaselineCase(
                design="forge",
                doc_type=DOC_TYPE_MAIN,
            )
            sentinel_case = baselines.VisualBaselineCase(
                design="sentinel",
                doc_type=DOC_TYPE_RECOVERY,
            )
            sentinel_main_case = baselines.VisualBaselineCase(
                design="sentinel",
                doc_type=DOC_TYPE_MAIN,
            )

            report = baselines.render_visual_baselines(
                root / "baselines",
                cases=(forge_case, sentinel_case, sentinel_main_case),
                rasterize="never",
                renderer=_fake_pdf_renderer,
                require_checks=False,
            )
            report_path = root / "baselines" / baselines.MANIFEST_NAME
            saved_report = json.loads(report_path.read_text(encoding="utf-8"))

        renders = {
            case.case_id: [rendered.renderer for rendered in case.renders] for case in report.cases
        }
        self.assertEqual(renders["forge/main"], ["direct"])
        self.assertEqual(renders["sentinel/recovery"], ["direct"])
        self.assertEqual(renders["sentinel/main"], ["direct"])
        self.assertEqual(report.schema_version, 9)
        self.assertIn("not pixel-perfect", report.visual_review_note)
        self.assertIn("existing render style", report.visual_review_note)
        self.assertEqual(saved_report["visual_review_note"], report.visual_review_note)

    def test_signing_key_shard_is_reported_as_supported_and_rendered(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            signing_case = baselines.VisualBaselineCase(
                design="forge",
                doc_type=DOC_TYPE_SIGNING_KEY_SHARD,
            )

            report = baselines.render_visual_baselines(
                root / "baselines",
                cases=(signing_case,),
                rasterize="never",
                renderer=_fake_pdf_renderer,
                require_checks=False,
            )

        self.assertTrue(report.cases[0].direct_supported)
        self.assertEqual(
            [rendered.renderer for rendered in report.cases[0].renders],
            ["direct"],
        )

    def test_direct_renderer_rejects_unsupported_case(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            case = baselines.VisualBaselineCase(
                design="archive",
                doc_type=DOC_TYPE_KIT_INDEX,
            )

            with self.assertRaisesRegex(ValueError, "does not support"):
                baselines.render_visual_baselines(
                    Path(temp_dir) / "baselines",
                    cases=(case,),
                    rasterize="never",
                    renderer=_fake_pdf_renderer,
                )

    def test_every_design_and_document_numbers_its_fallback_lines(self) -> None:
        """The check of the number size is skipped where this answers False: hold every answer."""
        for design in ("archive", "forge", "ledger", "maritime", "sentinel"):
            for doc_type in (DOC_TYPE_RECOVERY, DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD):
                for paper in ("A4", "A5", "LETTER"):
                    case = baselines.VisualBaselineCase(design, doc_type, paper)
                    with self.subTest(case=case.case_id):
                        self.assertEqual(
                            len(baselines._fallback_holders(case)),
                            2 if doc_type == DOC_TYPE_RECOVERY else 1,
                            "a page whose rows are not found is not checked",
                        )
                        self.assertTrue(baselines.requires_manual_fallback_line_numbers(case))

    def test_lines_without_a_number_style_are_not_taken_for_numbered(self) -> None:
        case = baselines.VisualBaselineCase("forge", DOC_TYPE_SHARD, "LETTER")
        numbered = baselines.load_page_template(
            case.design, baselines.resolve_paper_size(case.paper_size)
        )
        plain = type(numbered).model_validate(_without_number_styles(numbered.model_dump()))
        baselines._fallback_holders.cache_clear()
        self.addCleanup(baselines._fallback_holders.cache_clear)

        with mock.patch.object(baselines, "load_page_template", return_value=plain):
            self.assertFalse(baselines.requires_manual_fallback_line_numbers(case))
            self.assertFalse(
                baselines.is_manual_fallback_line_number_component(case, "p1-fallback-3-number")
            )

    def test_manual_fallback_line_number_detection_uses_shared_components(self) -> None:
        archive_shard = baselines.VisualBaselineCase(
            design="archive",
            doc_type=DOC_TYPE_SHARD,
        )
        forge_recovery = baselines.VisualBaselineCase(
            design="forge",
            doc_type=DOC_TYPE_RECOVERY,
        )
        sentinel_recovery = baselines.VisualBaselineCase(
            design="sentinel",
            doc_type=DOC_TYPE_RECOVERY,
        )

        self.assertTrue(baselines.requires_manual_fallback_line_numbers(archive_shard))
        self.assertTrue(baselines.requires_manual_fallback_line_numbers(forge_recovery))
        self.assertTrue(baselines.requires_manual_fallback_line_numbers(sentinel_recovery))
        self.assertTrue(
            baselines.is_manual_fallback_line_number_component(
                archive_shard,
                "p1-fallback-1-number",
            )
        )
        self.assertTrue(
            baselines.is_manual_fallback_line_number_component(
                forge_recovery,
                "p2-fallback-0-3-0-number",
            )
        )
        self.assertTrue(
            baselines.is_fallback_component(archive_shard, "p1-fallback-1-words", "payload")
        )
        self.assertFalse(
            baselines.is_fallback_component(forge_recovery, "p2-fallback-0-3-0-number", "payload")
        )
        self.assertFalse(
            baselines.is_manual_fallback_line_number_component(archive_shard, "p1-fallback-0-title")
        )

    def test_typography_gate_rejects_text_below_six_points(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        rendered = SimpleNamespace(
            minimum_font_size_pt=5.99,
            layout_component_count=1,
            minimum_manual_fallback_line_number_font_size_pt=None,
        )

        with self.assertRaisesRegex(RuntimeError, "text font floor failed"):
            baselines.validate_typography_floor(case, rendered)

    def test_typography_gate_rejects_small_or_missing_manual_line_numbers(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_RECOVERY)
        for minimum_line_number_size, expected_message in (
            (None, "line-number size is missing"),
            (6.49, "line-number font floor failed"),
        ):
            with self.subTest(minimum_line_number_size=minimum_line_number_size):
                rendered = SimpleNamespace(
                    minimum_font_size_pt=6.0,
                    layout_component_count=1,
                    minimum_manual_fallback_line_number_font_size_pt=(minimum_line_number_size),
                )

                with self.assertRaisesRegex(RuntimeError, expected_message):
                    baselines.validate_typography_floor(case, rendered)

    def test_render_visual_baselines_rejects_layout_layout_failures(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        failures = (
            (
                SimpleNamespace(
                    layout_overflow=True,
                    layout_component_count=1,
                    separation_constraint_count=1,
                    separation_constraints_satisfied=True,
                ),
                "layout overflow",
            ),
            (
                SimpleNamespace(
                    layout_overflow=False,
                    layout_component_count=1,
                    separation_constraint_count=1,
                    separation_constraints_satisfied=False,
                ),
                "separation constraint",
            ),
        )

        for rendered, expected_message in failures:
            with (
                self.subTest(expected_message=expected_message),
                tempfile.TemporaryDirectory() as tmp,
            ):
                with mock.patch.object(
                    baselines,
                    "render_baseline",
                    return_value=rendered,
                ):
                    with self.assertRaisesRegex(RuntimeError, expected_message):
                        baselines.render_visual_baselines(
                            Path(tmp) / "baselines",
                            cases=(case,),
                            rasterize="never",
                        )

    def test_layout_gate_rejects_missing_layout_inventory(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        missing_cases = (
            (
                SimpleNamespace(
                    layout_overflow=None,
                    layout_component_count=0,
                    separation_constraint_count=0,
                    separation_constraints_satisfied=None,
                ),
                "layout report is missing",
            ),
            (
                SimpleNamespace(
                    layout_overflow=False,
                    layout_component_count=1,
                    separation_constraint_count=0,
                    separation_constraints_satisfied=None,
                ),
                "separation checks are missing",
            ),
        )

        for rendered, expected_message in missing_cases:
            with self.subTest(expected_message=expected_message):
                with self.assertRaisesRegex(RuntimeError, expected_message):
                    baselines.validate_layout_checks(case, rendered)

    def test_layout_gate_rejects_content_overlap_and_missing_visible_rects(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        missing = SimpleNamespace(
            layout_overflow=False,
            layout_component_count=1,
            separation_constraint_count=1,
            separation_constraints_satisfied=True,
            content_overlap_check_complete=False,
            content_overlap_count=0,
            content_overlap_pairs=(),
        )
        overlapping = SimpleNamespace(
            layout_overflow=False,
            layout_component_count=2,
            separation_constraint_count=1,
            separation_constraints_satisfied=True,
            content_overlap_check_complete=True,
            content_overlap_count=1,
            content_overlap_pairs=("heading (text) intersects qr (image)",),
        )

        with self.assertRaisesRegex(RuntimeError, "content-overlap measurements are incomplete"):
            baselines.validate_layout_checks(case, missing)
        with self.assertRaisesRegex(RuntimeError, "content overlap detected"):
            baselines.validate_layout_checks(case, overlapping)

    def test_content_overlap_check_covers_text_and_images_but_not_image_compounds(self) -> None:
        def component(
            component_id: str,
            component_type: str,
            rect: RenderRect,
            *,
            used_rect: RenderRect | None = None,
        ) -> ComponentLayout:
            return ComponentLayout(
                component_id=component_id,
                rect=rect,
                used_rect=used_rect,
                overflow=False,
                component_type=component_type,
            )

        text_rect = RenderRect(0.0, 0.0, 10.0, 10.0)
        components = (
            component("heading", "text", text_rect, used_rect=text_rect),
            component(
                "caption",
                "text",
                RenderRect(5.0, 5.0, 10.0, 10.0),
                used_rect=RenderRect(5.0, 5.0, 10.0, 10.0),
            ),
            component("qr-image", "image", RenderRect(12.0, 12.0, 10.0, 10.0)),
            component("qr-frame", "image", RenderRect(12.0, 12.0, 10.0, 10.0)),
        )

        complete, overlaps = baselines.find_content_overlaps(components)

        self.assertTrue(complete)
        self.assertEqual(len(overlaps), 3)
        self.assertFalse(any("qr-image (image) intersects qr-frame" in item for item in overlaps))

        missing_used_rect = component("missing", "text", text_rect)
        complete, _overlaps = baselines.find_content_overlaps((missing_used_rect,))
        self.assertFalse(complete)

    def test_layout_content_overlap_check_is_page_local(self) -> None:
        rect = RenderRect(5.0, 5.0, 20.0, 5.0)
        pages = tuple(
            SimpleNamespace(
                page_number=page_number,
                components=(
                    ComponentLayout(
                        component_id=f"page-{page_number}-title",
                        component_type="text",
                        rect=rect,
                        used_rect=rect,
                    ),
                ),
            )
            for page_number in (1, 2)
        )

        complete, overlaps = baselines.find_layout_content_overlaps(pages)

        self.assertTrue(complete)
        self.assertEqual(overlaps, ())

    def test_content_overlap_check_rejects_untyped_visible_components(self) -> None:
        rect = RenderRect(5.0, 5.0, 20.0, 5.0)
        component = ComponentLayout(
            component_id="untyped-visible-component",
            component_type=None,
            rect=rect,
            used_rect=rect,
        )

        complete, overlaps = baselines.find_content_overlaps((component,))

        self.assertFalse(complete)
        self.assertEqual(overlaps, ())

    def test_production_default_rejects_synthetic_renderer_without_layout(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "layout report is missing"):
                baselines.render_visual_baselines(
                    Path(temp_dir) / "baselines",
                    cases=(case,),
                    rasterize="never",
                    renderer=_fake_pdf_renderer,
                )

    def test_page_label_check_rejects_missing_and_incomplete_measurements(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        missing = SimpleNamespace(
            numbered_page_count=None,
            all_pages_numbered=None,
            page_count=2,
        )
        incomplete = SimpleNamespace(
            numbered_page_count=1,
            all_pages_numbered=False,
            page_count=2,
        )

        with self.assertRaisesRegex(RuntimeError, "page-number measurements are missing"):
            baselines.validate_page_labels(case, missing)
        with self.assertRaisesRegex(RuntimeError, "page-label coverage mismatch"):
            baselines.validate_page_labels(case, incomplete)

    def test_shard_page_count_gate_requires_one_page_and_one_physical_qr(self) -> None:
        shard_case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_SHARD)
        signing_case = baselines.VisualBaselineCase(
            design="sentinel",
            doc_type=DOC_TYPE_SIGNING_KEY_SHARD,
        )
        valid = SimpleNamespace(page_count=1, expected_qr_count=1)

        baselines.validate_single_page_documents(shard_case, valid)
        baselines.validate_single_page_documents(signing_case, valid)

        with self.assertRaisesRegex(RuntimeError, "single-page shard requirement failed"):
            baselines.validate_single_page_documents(
                shard_case,
                SimpleNamespace(page_count=2, expected_qr_count=2),
            )
        with self.assertRaisesRegex(RuntimeError, "single-QR shard requirement failed"):
            baselines.validate_single_page_documents(
                signing_case,
                SimpleNamespace(page_count=1, expected_qr_count=2),
            )

        main_case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        baselines.validate_single_page_documents(
            main_case,
            SimpleNamespace(page_count=3, expected_qr_count=12),
        )

    def test_poppler_gate_is_strict_by_default_but_portable_tests_can_opt_out(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        missing = SimpleNamespace(
            poppler_clean=None,
            poppler_warning_count=None,
            poppler_skipped_reason="Poppler tools not found",
        )

        with self.assertRaisesRegex(RuntimeError, "Poppler result is missing"):
            baselines.validate_poppler_result(
                case,
                missing,
                strict_external_tools=True,
            )
        baselines.validate_poppler_result(
            case,
            missing,
            strict_external_tools=False,
        )

        failed = SimpleNamespace(
            poppler_clean=False,
            poppler_warning_count=1,
            poppler_skipped_reason=None,
        )
        with self.assertRaisesRegex(RuntimeError, "Poppler reported"):
            baselines.validate_poppler_result(
                case,
                failed,
                strict_external_tools=False,
            )
        incomplete = SimpleNamespace(
            poppler_clean=True,
            poppler_warning_count=None,
            poppler_skipped_reason=None,
        )
        with self.assertRaisesRegex(RuntimeError, "warning count is missing"):
            baselines.validate_poppler_result(
                case,
                incomplete,
                strict_external_tools=False,
            )

    def test_qr_check_requires_embedded_whole_page_and_physical_size_results(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_MAIN)
        valid = {
            "expected_qr_count": 2,
            "decoded_qr_count": 2,
            "qr_scan_succeeded": True,
            "minimum_qr_image_size_mm": baselines.MINIMUM_QR_IMAGE_SIZE_MM,
            "composited_decoded_qr_count": 2,
            "composited_qr_scan_succeeded": True,
            "composited_qr_scan_skipped_reason": None,
        }
        failures = (
            ({**valid, "expected_qr_count": None}, "QR summary is missing"),
            ({**valid, "qr_scan_succeeded": None}, "embedded QR payload mismatch or missing scan"),
            ({**valid, "minimum_qr_image_size_mm": None}, "minimum QR size is missing"),
            (
                {
                    **valid,
                    "minimum_qr_image_size_mm": baselines.MINIMUM_QR_IMAGE_SIZE_MM - 0.01,
                },
                "QR physical-size floor failed",
            ),
            (
                {**valid, "composited_qr_scan_succeeded": False},
                "composited QR payload mismatch",
            ),
            (
                {**valid, "composited_decoded_qr_count": None},
                "whole-page QR scan count is missing",
            ),
            (
                {
                    **valid,
                    "composited_qr_scan_succeeded": None,
                    "composited_qr_scan_skipped_reason": "pdftoppm not found",
                },
                "whole-page QR scan result is missing",
            ),
        )

        for render_values, expected_message in failures:
            with self.subTest(expected_message=expected_message):
                with self.assertRaisesRegex(RuntimeError, expected_message):
                    baselines.validate_qr_scans(
                        case,
                        SimpleNamespace(**render_values),
                        strict_external_tools=True,
                    )

        missing_composited = SimpleNamespace(
            **{
                **valid,
                "composited_qr_scan_succeeded": None,
                "composited_qr_scan_skipped_reason": "pdftoppm not found",
            }
        )
        baselines.validate_qr_scans(
            case,
            missing_composited,
            strict_external_tools=False,
        )

    def test_render_visual_baselines_requires_fallback_document_summary(self) -> None:
        case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_RECOVERY)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "rendered document summary is missing"):
                baselines.render_visual_baselines(
                    Path(temp_dir) / "baselines",
                    cases=(case,),
                    rasterize="never",
                    renderer=_fake_pdf_renderer,
                )

    def test_fallback_summary_gate_rejects_incomplete_or_inconsistent_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            case = baselines.VisualBaselineCase(design="forge", doc_type=DOC_TYPE_RECOVERY)
            inputs = baselines.build_sample_inputs(case, Path(temp_dir) / "recovery.pdf")

        sections = inputs.fallback_sections
        valid_layout = FallbackSummary(
            section_frame_digests=tuple(frame_digest(section.frame) for section in sections),
            section_titles=tuple(section.label for section in sections),
            expected_section_count=len(sections),
            emitted_block_count=len(sections),
            emitted_line_count=2,
            consumed_section_count=len(sections),
            fully_consumed=True,
            emitted_fallback_lines=("line one", "line two"),
        )
        invalid_summaries = (
            replace(valid_layout, fully_consumed=False),
            replace(valid_layout, emitted_line_count=3),
            replace(valid_layout, consumed_section_count=len(sections) - 1),
        )

        for fallback_summary in invalid_summaries:
            with self.subTest(fallback_summary=fallback_summary):
                result = RenderResult(
                    fallback_summary=fallback_summary,
                    document_summary=RenderedDocumentSummary(
                        output_path=str(inputs.output_path),
                        doc_type=inputs.doc_type,
                        frame_digests=tuple(frame_digest(frame) for frame in inputs.frames),
                        encoded_payload_count=len(inputs.frames),
                        physical_qr_count=0,
                        fallback_summary=fallback_summary,
                    ),
                )

                with self.assertRaisesRegex(RuntimeError, "fallback summary failed"):
                    baselines.validate_fallback_output(case, inputs, result)

    def test_measure_png_pair_diagnostic_reports_pixel_delta(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference = root / "reference.png"
            direct = root / "direct.png"
            Image.new("RGB", (2, 2), (255, 255, 255)).save(reference)
            Image.new("RGB", (2, 2), (0, 255, 255)).save(direct)

            diagnostic = baselines.measure_png_pair_diagnostic(
                root, reference, direct, page_number=1
            )
            diff_exists = (root / "diff-1.png").exists()

        self.assertEqual(diagnostic.status, "measured")
        self.assertEqual(diagnostic.diff_png, "diff-1.png")
        self.assertTrue(diff_exists)
        self.assertEqual(diagnostic.max_abs_delta, 255)
        self.assertGreater(diagnostic.mean_abs_delta, 0)
        self.assertEqual(
            [region.name for region in diagnostic.regions],
            ["header", "body", "footer"],
        )
        self.assertEqual(diagnostic.regions[0].bbox_px, (0, 0, 2, 1))

    def test_measure_png_pair_diagnostic_normalizes_tiny_size_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            reference = root / "reference.png"
            direct = root / "direct.png"
            Image.new("RGB", (2, 2), (255, 255, 255)).save(reference)
            Image.new("RGB", (3, 2), (255, 255, 255)).save(direct)

            diagnostic = baselines.measure_png_pair_diagnostic(
                root, reference, direct, page_number=1
            )

        self.assertEqual(diagnostic.status, "measured-normalized-size")
        self.assertEqual(diagnostic.width_px, 2)
        self.assertEqual(diagnostic.height_px, 2)
        self.assertEqual(diagnostic.max_abs_delta, 0)
        self.assertEqual(diagnostic.regions[-1].bbox_px, (0, 1, 2, 2))


def _minimum_paper(design: str, doc_type: str, display_name: str = "Minimum") -> PaperSize:
    support = list_design_definitions()[design].page_support_for(doc_type)
    return PaperSize("MINIMUM", display_name, support.minimum_width_mm, support.minimum_height_mm)


def _matrix_cases(design: str, paper: str) -> tuple[baselines.VisualBaselineCase, ...]:
    """Return every document of a design, on one of the matrix papers."""
    papers = {future.name: future for future in FUTURE_PAPERS}
    return tuple(
        baselines.VisualBaselineCase(
            design, doc_type, paper, papers.get(paper) or _minimum_paper(design, doc_type)
        )
        for doc_type in sorted(list_design_definitions()[design].documents)
    )


@pytest.fixture(scope="module")
def checked_matrix(tmp_path_factory):
    """Print and check the documents of a design on a matrix paper, once for all who ask."""

    @cache
    def render(design: str, paper: str) -> baselines.BaselineReport:
        return baselines.render_visual_baselines(
            tmp_path_factory.mktemp(f"{design}-{paper}"),
            cases=_matrix_cases(design, paper),
            rasterize="never",
            strict_external_tools=False,
        )

    return render


def test_matrix_has_every_document_of_every_design() -> None:
    counts = {
        paper: sum(len(_matrix_cases(design, paper)) for design in DESIGNS)
        for paper in MATRIX_PAPERS
    }
    assert counts == {"MINIMUM": 27, "LEGAL": 27, "A3": 27}


@pytest.mark.parametrize("paper", MATRIX_PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_every_document_of_a_design_renders_on_its_smallest_and_on_future_papers(
    checked_matrix, design: str, paper: str
) -> None:
    report = checked_matrix(design, paper)

    cases = _matrix_cases(design, paper)
    assert [case.case_id for case in report.cases] == [case.case_id for case in cases]
    for case, printed in zip(cases, report.cases, strict=True):
        rendered = printed.renders[0]
        assert rendered.page_count > 0, case.case_id
        assert not rendered.layout_overflow, case.case_id
        assert rendered.layout_component_count > 0, case.case_id
        assert rendered.separation_constraint_count > 0, case.case_id
        assert rendered.separation_constraints_satisfied, case.case_id
        _assert_typography_floors(case, rendered)
        assert rendered.qr_scan_succeeded in {True, None}, case.case_id
        assert rendered.all_pages_numbered, case.case_id
        # None without Poppler: the next test says that these two were not made.
        assert rendered.poppler_clean in {True, None}, case.case_id
        assert rendered.composited_qr_scan_succeeded in {True, None}, case.case_id


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="pdftoppm not found")
@pytest.mark.parametrize("paper", MATRIX_PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
def test_poppler_reads_every_document_and_code_of_the_matrix(
    checked_matrix, design: str, paper: str
) -> None:
    for printed in checked_matrix(design, paper).cases:
        rendered = printed.renders[0]
        assert rendered.poppler_clean is True, printed.case_id
        assert rendered.composited_qr_scan_succeeded is True, printed.case_id


def _assert_typography_floors(
    case: baselines.VisualBaselineCase, rendered: baselines.RenderedBaseline
) -> None:
    assert rendered.minimum_font_size_pt is not None, case.case_id
    assert rendered.minimum_font_size_pt >= baselines.MINIMUM_TEXT_FONT_SIZE_PT, case.case_id
    if not baselines.requires_manual_fallback_line_numbers(case):
        return
    number_size = rendered.minimum_manual_fallback_line_number_font_size_pt
    assert number_size is not None, case.case_id
    assert number_size >= baselines.MINIMUM_MANUAL_FALLBACK_LINE_NUMBER_FONT_SIZE_PT, case.case_id


# The most pages that the sample recovery document of a design may take.
RECOVERY_PAGE_CEILINGS = {
    "archive": {"A4": 3, "LETTER": 4},
    "forge": {"A4": 5, "LETTER": 5},
    "ledger": {"A4": 3, "LETTER": 3},
    "maritime": {"A4": 3, "LETTER": 3},
    "sentinel": {"A4": 6, "LETTER": 6},
}


@pytest.mark.parametrize(
    "design",
    [
        name
        for name, design in list_design_definitions().items()
        if DOC_TYPE_RECOVERY in design.documents
    ],
)
def test_recovery_fallback_reflows_to_measured_page_capacity(tmp_path: Path, design: str) -> None:
    papers = (
        PaperSize("A4", "A4", 210.0, 297.0),
        PaperSize("LETTER", "Letter", 215.9, 279.4),
        PaperSize("FUTURE_PORTRAIT", "Future portrait", 260.0, 360.0),
        PaperSize("FUTURE_TALL", "Future tall", 260.0, 450.0),
        _minimum_paper(design, DOC_TYPE_RECOVERY, f"{design} minimum recovery page"),
    )
    pages: dict[str, int] = {}
    longest_line: dict[str, int] = {}
    for paper in papers:
        case = baselines.VisualBaselineCase(design, DOC_TYPE_RECOVERY, paper.name, paper)
        inputs = baselines.build_sample_inputs(case, tmp_path / f"{paper.name}.pdf")

        result = render_frames_to_pdf(inputs)

        assert result.layout_report is not None, case.case_id
        assert result.fallback_summary is not None, case.case_id
        assert not result.layout_report.overflow, case.case_id
        longest_line[paper.name] = _assert_fallback_page_occupancy(case, result)
        validate_fallback_text_in_pdf(
            document_label=case.case_id,
            reader=PdfReader(inputs.output_path),
            fallback_sections=inputs.fallback_sections or (),
            fallback_summary=result.fallback_summary,
        )
        pages[paper.name] = len(result.layout_report.pages)

    assert pages["A4"] <= RECOVERY_PAGE_CEILINGS[design]["A4"]
    assert pages["LETTER"] <= RECOVERY_PAGE_CEILINGS[design]["LETTER"]
    assert longest_line["LETTER"] >= longest_line["A4"]
    assert pages["FUTURE_PORTRAIT"] <= pages["A4"]
    assert (
        longest_line["FUTURE_PORTRAIT"] > longest_line["A4"]
        or pages["FUTURE_PORTRAIT"] < pages["A4"]
    ), "a larger page must increase fallback width or vertical capacity"
    assert pages["FUTURE_TALL"] <= pages["FUTURE_PORTRAIT"]
    assert longest_line["FUTURE_TALL"] >= longest_line["FUTURE_PORTRAIT"]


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


@pytest.mark.parametrize(
    ("payload_name", "payload_size"), (("compact", 400), ("maximum", MAX_SHARD_CBOR_BYTES))
)
@pytest.mark.parametrize(
    "paper",
    (
        PaperSize("A4", "A4", 210.0, 297.0),
        PaperSize("LETTER", "Letter", 215.9, 279.4),
        PaperSize("FUTURE_PORTRAIT", "Future portrait", 260.0, 360.0),
    ),
    ids=lambda paper: paper.name,
)
@pytest.mark.parametrize("doc_type", (DOC_TYPE_SHARD, DOC_TYPE_SIGNING_KEY_SHARD))
@pytest.mark.parametrize("design", DESIGNS)
def test_shard_fallback_text_adapts_to_its_measured_container_width(
    tmp_path: Path,
    design: str,
    doc_type: str,
    paper: PaperSize,
    payload_name: str,
    payload_size: int,
) -> None:
    case = baselines.VisualBaselineCase(design, doc_type, paper.name, paper)
    inputs = baselines.build_sample_inputs(case, tmp_path / f"{payload_name}.pdf")
    frame = replace(inputs.frames[0], data=b"s" * payload_size)
    inputs = replace(
        inputs, frames=(frame,), fallback_sections=(FallbackSection(label=None, frame=frame),)
    )

    result = render_frames_to_pdf(inputs)

    assert result.layout_report is not None
    (page,) = result.layout_report.pages
    (panel,) = (
        component.rect
        for component in page.components
        if component.component_type == "panel"
        and baselines.is_fallback_component(case, component.component_id, "panel")
    )
    lines = tuple(
        component
        for component in page.components
        if baselines.is_fallback_component(case, component.component_id, "payload")
        and component.used_rect is not None
    )
    assert lines
    columns: dict[float, list[ComponentLayout]] = {}
    for line in lines:
        columns.setdefault(round(line.rect.x_mm, 2), []).append(line)

    if payload_name == "compact":
        assert len(columns) == 1
        assert lines[0].rect.width_mm >= panel.width_mm * 0.75
    else:
        assert len(columns) <= 2

    for column_lines in columns.values():
        ordered = sorted(column_lines, key=lambda item: item.rect.y_mm)
        for line in ordered[:-1] or ordered:
            assert line.used_rect is not None
            assert line.used_rect.width_mm >= line.rect.width_mm * 0.78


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


if __name__ == "__main__":
    unittest.main()
