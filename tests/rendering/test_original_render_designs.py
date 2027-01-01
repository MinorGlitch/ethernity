"""Check each supported PDF once against its layout, print standards and approved artwork."""

import json
import os
import re
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageChops
from pypdf import PdfReader
from scripts import render_visual_baselines as baselines

from ethernity.encoding.fallback_text import split_fallback_line_label
from tests.support.documents import assert_matches_plan, assert_page_roles, layout_faults
from tests.support.samples import A4, A5, PAPERS, SHARD_KINDS, TYPED_KINDS, every_document

SAMPLES = baselines.discover_design_cases()

REFERENCE = Path(__file__).parents[1] / "fixtures" / "render" / "original-designs"
MANIFEST = json.loads((REFERENCE / "manifest.json").read_text())
REVISED = REFERENCE.parent / "revised-designs"
REVISIONS = json.loads((REVISED / "manifest.json").read_text())
CASES = {
    f"{case}-{MANIFEST['paper']}": (REFERENCE, case, page_count, MANIFEST["scale"])
    for case, page_count in MANIFEST["cases"].items()
}
CASES.update(
    {
        case: (REVISED, case, page_count, REVISIONS["scale"])
        for case, page_count in REVISIONS["cases"].items()
    }
)


def test_every_design_document_and_paper_is_checked():
    registered = {(c.design, c.doc_type, c.paper_size) for c in SAMPLES}
    expected = {
        (d, k, p.name) for d, k, p in (case.values for case in every_document(papers=PAPERS))
    }
    assert registered == expected
    assert len(registered) == len(SAMPLES)
    assert CASES.keys() <= {"-".join(key) for key in registered}
    # Every design has approved A4 artwork. These three have references on every paper.
    assert REVISIONS["cases"].keys() == {
        f"{design}-{kind}-{paper}"
        for design, kind, paper in expected
        if paper == "A4" or design in ("archive", "ledger", "maritime")
    }


@pytest.mark.parametrize("case", SAMPLES, ids=lambda c: c.case_id)
def test_supported_document(tmp_path, printed_sample, case):
    design, kind, paper = case.design, case.doc_type, case.paper_size
    sample = printed_sample(design, kind, paper)

    def use_sample(inputs):
        # The baseline script reads the same PDF whose measured layout we inspect.
        assert inputs == replace(sample.inputs, output_path=inputs.output_path)
        return sample.copy_to(inputs.output_path)

    strict = bool(shutil.which("pdftoppm") or (sys.platform == "linux" and os.getenv("CI")))
    report = baselines.render_visual_baselines(
        tmp_path,
        cases=(case,),
        renderer=use_sample,
        rasterize="never",
        strict_external_tools=strict,
    )
    (checked,) = report.cases
    assert checked.case_id == case.case_id and checked.direct_supported
    (saved,) = json.loads((tmp_path / baselines.MANIFEST_NAME).read_text())["cases"]
    assert saved["case_id"] == case.case_id
    (rendered,) = checked.renders
    assert rendered.renderer == "direct" and rendered.page_count > 0
    if strict:
        assert rendered.poppler_clean and rendered.composited_qr_scan_succeeded

    layout = sample.result.layout_report
    assert layout is not None
    assert layout_faults(layout) == []
    assert_matches_plan(sample.inputs, sample.result)
    _brings_its_fonts(sample.path)
    _assert_design_details(case, sample, rendered)
    if kind in ("recovery", "kit_index") and sample.inputs.page_size in (A4, A5):
        assert_page_roles(sample.inputs, layout)
    if kind == "recovery":
        assert not sample.inputs.render_qr and sample.inputs.render_fallback
        assert sample.inputs.recovery_meta is not None
        assert len(sample.inputs.fallback_sections) == 2
    if kind == "kit":
        _assert_kit_guide(sample)
    if kind == "kit_index":
        assert sample.inputs.frames == sample.inputs.qr_payloads == ()
        assert not sample.inputs.render_qr and not sample.inputs.render_fallback
        assert sample.inputs.context["kit_qr_chunk_count"] == 14
    if kind in TYPED_KINDS:
        assert baselines.requires_manual_fallback_line_numbers(case)
        if paper == "A4":
            _assert_copy_order(sample)

    reference = f"{design}-{kind}-{paper}"
    if reference in CASES:
        _assert_artwork(tmp_path, sample.path, reference)


def _assert_design_details(case, sample, rendered):
    design, kind, paper = case.design, case.doc_type, case.paper_size
    if (design, kind, paper) == ("sentinel", "main", "A4"):
        # Four QR slots on page one, nine on each continuation.
        labels = [re.findall(r"\bSEGMENT (\d+)\b", text.upper()) for text in sample.texts]
        assert [len(page) for page in labels] == [4, 9, 7]
        assert [int(label) for page in labels for label in page] == list(range(1, 21))
    if design == "archive" and paper == "A5":
        stamp = sample.inputs.context["created_timestamp_utc"]
        assert all(text.count(stamp) == (kind != "kit") for text in sample.texts)
    if design in ("ledger", "maritime"):
        if kind in ("main", "kit"):
            assert rendered.minimum_qr_image_size_mm >= (59 if paper == "A5" else 48)
        if kind == "main":
            assert "Scan every QR code" in sample.texts[0]
            assert "type every line of the recovery document" in sample.texts[0]
            assert all("Scan every QR code" not in text for text in sample.texts[1:])
        if kind in SHARD_KINDS:
            (text,) = sample.texts
            assert text.count("PAGE 1 / 1") == 1
            assert "1 / 3" in text and "SHARD PAYLOAD" in text
        if paper == "A5" and kind != "kit":
            for page in sample.result.layout_report.pages:
                _assert_header_clearance(page)


def _assert_kit_guide(sample):
    """Read the reconstruction steps from the last page independently of the copy catalog."""
    guide = " ".join(sample.texts[-1].split())
    assert "REBUILD THE RECOVERY KIT" in guide
    assert "START 01, then START 02" in guide
    assert "one plain-text file." in guide
    assert "Save as start.html and open it in a browser." in guide
    assert "Paste the other codes into the page in any order." in guide
    assert "Save recovery kit" in guide and "downloaded HTML" in guide
    assert "One or two codes will not scan: leave them out. The spares replace them." in guide
    assert not any(
        c.component_type == "image" for c in sample.result.layout_report.pages[-1].components
    )
    if sample.inputs.page_size != A5:
        assert "Disconnect before adding your backup and recovery secrets." in guide
        assert "Startup fails: use the START COPY codes." in guide
    if sample.inputs.design_name in ("archive", "ledger", "maritime"):
        assert "Disconnect before entering recovery secrets." in guide
        assert "Keep the printed kit in case the digital copy is lost." in guide
        for text in sample.texts:
            assert sample.inputs.context["doc_id"] not in text and "CREATED" not in text.upper()
            assert len(re.findall(r"\bPAGE \d+ / \d+\b", text.upper())) == 1


def _assert_header_clearance(page):
    """A value touching its label or the border of its box looks cut off."""
    parts = {part.component_id: part for part in page.components}
    values = 0
    for key, value in parts.items():
        if "-meta-value-" not in key:
            continue
        box = parts.get(key.replace("-meta-value-", "-meta-rule-"))
        if box is None:
            continue
        label = parts[key.replace("-meta-value-", "-meta-label-")]
        assert box.rect.right_mm - value.used_rect.right_mm >= 0.75
        assert value.used_rect.x_mm - label.used_rect.right_mm >= 0.75
        assert value.font_size_pt >= 6.5
        values += 1
    assert values >= 2


def _brings_its_fonts(path):
    """Every page has fonts, and the file of each one is in the PDF."""
    for page in PdfReader(path).pages:
        fonts = page["/Resources"]["/Font"]
        assert fonts
        for reference in fonts.values():
            font = reference.get_object()
            assert font["/Subtype"] == "/Type0", font["/BaseFont"]
            descriptor = font["/DescendantFonts"][0].get_object()["/FontDescriptor"]
            assert descriptor["/FontFile2"].get_data(), font["/BaseFont"]


def _assert_copy_order(sample):
    inputs, result = sample.inputs, sample.result
    expected = [
        line.replace(" ", "")
        for line in result.document_summary.fallback_summary.emitted_fallback_lines
    ]
    with pdfium.PdfDocument(str(inputs.output_path)) as pdf:
        copied = [
            line for page in pdf for line in page.get_textpage().get_text_range().splitlines()
        ]
    payloads = [split_fallback_line_label(line)[1] for line in copied]
    normalized = [re.sub(r"[\s\ue000-\uf8ff]", "", payload) for payload in payloads]
    lines = set(expected)
    assert [line for line in normalized if line in lines] == expected


def _assert_artwork(tmp_path, path, case):
    reference_root, stem, page_count, scale = CASES[case]
    with pdfium.PdfDocument(str(path)) as pdf:
        assert len(pdf) == page_count
        for index, page in enumerate(pdf, 1):
            actual = page.render(scale=scale).to_pil().convert("RGB")
            with Image.open(reference_root / f"{stem}-{index}.webp") as reference:
                assert actual.size == reference.size
                diff = ImageChops.difference(actual, reference.convert("RGB"))
            channels = diff.split()
            changed = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
            # A component translation can round six border-edge pixels differently in PDFium.
            # This permits subpixel arithmetic noise, not a moved line, glyph, or missing element.
            changed_pixels = actual.width * actual.height - changed.histogram()[0]
            if changed_pixels > 16:
                actual.save(tmp_path / f"{case}-{index}-actual.png")
                diff.save(tmp_path / f"{case}-{index}-diff.png")
            assert changed_pixels <= 16, f"{case} page {index}: {changed_pixels} pixels changed"
