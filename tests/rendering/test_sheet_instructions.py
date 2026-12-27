"""The instructions on a sheet are readable on every paper."""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import pairwise

import pytest
from pypdf import PdfReader
from scripts.render_visual_baselines import VisualBaselineCase, build_sample_inputs

from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.types import DocumentOrigin, ShardPosition

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

DESIGNS = ("archive", "forge", "ledger", "maritime", "sentinel")
PAPERS = ("A4", "LETTER", "A5")
ORIGINS = {
    "backup": DocumentOrigin("root_backup"),
    "rebuilt": DocumentOrigin("rebuilt_backup"),
    **{
        mode.value: DocumentOrigin(
            "extension", extension_index=127, root_doc_id="11" * 8, update_mode=mode
        )
        for mode in UpdateMode
    },
    "replacement": DocumentOrigin("replacement_recovery"),
}
MAIN_ORIGINS = tuple(origin for origin in ORIGINS if origin != "replacement")


@pytest.fixture
def first_page(tmp_path, printed_sample):
    """Print a document of an origin; return the layout and the text of its first page."""

    def first_page(design, doc_type, paper, origin, **changes):
        if origin == "backup" and not changes:
            # The samples are the documents of a backup.
            sample = printed_sample(design, doc_type, paper)
            result, path = sample.result, sample.path
        else:
            path = tmp_path / "sheet.pdf"
            inputs = build_sample_inputs(VisualBaselineCase(design, doc_type, paper), path)
            result = render_frames_to_pdf(replace(inputs, origin=ORIGINS[origin], **changes))
        text = " ".join(PdfReader(path).pages[0].extract_text().split())
        return result.layout_report.pages[0], text

    return first_page


def _code_and_lines(page):
    placed = [
        (part.component_id, part.rect, getattr(part, "font_size_pt", None))
        for part in page.components
        if re.search(r"qr-image$|-(number|words)$", part.component_id)
    ]
    assert len(placed) > 5
    return placed


@pytest.mark.parametrize("origin", MAIN_ORIGINS)
@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", ("forge", "sentinel"))
def test_steps_of_a_main_document_have_one_text_size(first_page, design, paper, origin):
    page, _ = first_page(design, "main", paper, origin)
    sizes = [
        part.font_size_pt
        for part in page.components
        if re.search(r"-(directive-text|step)-\d$", part.component_id)
    ]
    if design == "forge" and paper == "A5":
        assert not sizes  # The steps are one text there.
    else:
        assert len(sizes) >= 3
        assert len(set(sizes)) == 1


@pytest.mark.parametrize("origin", MAIN_ORIGINS)
@pytest.mark.parametrize("paper", ("A4", "LETTER"))
def test_checklists_of_a_sentinel_recovery_document_are_evenly_spaced(first_page, paper, origin):
    page, _ = first_page("sentinel", "recovery", paper, origin)
    parts = {part.component_id.split("-0-0-")[-1]: part for part in page.components}
    sizes = set()
    for checklist in ("workspace", "completion"):
        lines = [parts[f"{checklist}-line-{index}"] for index in range(3)]
        gaps = [lower.rect.y_mm - upper.rect.bottom_mm for upper, lower in pairwise(lines)]
        assert gaps == pytest.approx([1.5, 1.5])
        assert not any(line.overflow for line in lines)
        sizes.update(line.font_size_pt for line in lines)
    assert len(sizes) == 1


@pytest.mark.parametrize("paper", ("A4", "LETTER"))
@pytest.mark.parametrize("design", ("archive", "forge", "sentinel"))
def test_cards_beside_the_kit_steps_have_one_text_size(printed_sample, design, paper):
    pages = printed_sample(design, "kit", paper).result.layout_report.pages
    cards = [
        part
        for part in pages[-1].components
        if re.search(r"-(info|summary)-body-\d-\d$", part.component_id)
    ]
    assert len(cards) == 6
    assert len({part.font_size_pt for part in cards}) == 1
    assert not any(part.overflow for part in cards)


def test_warning_on_a_small_forge_sheet_stands_clear_of_the_typed_lines(first_page):
    shard = ShardPosition(index=200, total=255, threshold=128)
    page, _ = first_page("forge", "shard", "A5", "replacement", shard=shard)
    parts = {part.component_id.split("-0-")[-1]: part for part in page.components}
    warning, code = parts["replacement-warning"], parts["sheet-qr-image"]
    height = len(warning.text_lines) * warning.font_size_pt * 25.4 / 72 * 1.2
    # The typed lines can start right below the code.
    assert warning.rect.y_mm + height <= code.rect.bottom_mm - 1


@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize(
    ("doc_type", "tested"),
    (("shard", "restored"), ("signing_key_shard", "recovered the signing key")),
)
def test_replacement_shards_print_the_warning_about_older_shards(
    first_page, doc_type, tested, design, paper
):
    warning = (
        f"Do not destroy any older shard until you have {tested} once "
        "with the shards you will keep."
    )
    ordinary, text = first_page(design, doc_type, paper, "backup")
    assert "older shard" not in text

    replacement, text = first_page(design, doc_type, paper, "replacement")
    assert text.count(warning) == 1
    assert not replacement.overflow_component_ids
    # The code and the lines to type keep their place and size.
    assert _code_and_lines(replacement) == _code_and_lines(ordinary)
