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
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.samples import DESIGNS, PAPER_NAMES

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

ORIGINS = {
    "backup": DocumentOrigin("root_backup"),
    **{
        mode.value: DocumentOrigin(
            "extension", extension_index=127, root_doc_id="11" * 8, update_mode=mode
        )
        for mode in UpdateMode
    },
    "replacement": DocumentOrigin("replacement_recovery"),
}
MAIN_ORIGINS = tuple(origin for origin in ORIGINS if origin != "replacement")
# The papers on which each step of a main document is a text of its own.
SEPARATE_STEPS = {"forge": ("A4", "LETTER"), "sentinel": PAPER_NAMES}


@pytest.fixture
def printed(tmp_path, printed_sample):
    """Print a document of an origin; return its inputs and the answer of the renderer."""

    def printed(design, doc_type, paper, origin, **changes):
        if origin == "backup" and not changes:
            # The samples are the documents of a backup.
            sample = printed_sample(design, doc_type, paper)
            return sample.inputs, sample.result
        case = VisualBaselineCase(design, doc_type, paper)
        inputs = build_sample_inputs(case, tmp_path / "sheet.pdf")
        inputs = replace(inputs, origin=ORIGINS[origin], **changes)
        return inputs, render_frames_to_pdf(inputs)

    return printed


def _first_page(inputs, result):
    """Return the layout and the text of the first page of a printed document."""
    text = " ".join(PdfReader(inputs.output_path).pages[0].extract_text().split())
    return result.layout_report.pages[0], text


def _code_and_lines(page):
    placed = [
        (part.component_id, part.rect, getattr(part, "font_size_pt", None))
        for part in page.components
        if re.search(r"qr-image$|-(number|words)$", part.component_id)
    ]
    assert len(placed) > 5
    return placed


def _sizes_of_steps(page):
    return [
        part.font_size_pt
        for part in page.components
        if re.search(r"-(directive-text|step)-\d$", part.component_id)
    ]


@pytest.mark.parametrize("origin", MAIN_ORIGINS)
@pytest.mark.parametrize(
    "design,paper",
    [(design, paper) for design, papers in SEPARATE_STEPS.items() for paper in papers],
)
def test_steps_of_a_main_document_have_one_text_size(printed, design, paper, origin):
    page, _ = _first_page(*printed(design, "main", paper, origin))
    sizes = _sizes_of_steps(page)
    assert len(sizes) >= 3
    assert len(set(sizes)) == 1


def test_steps_of_a_small_forge_main_document_are_one_text(printed):
    page, _ = _first_page(*printed("forge", "main", "A5", "backup"))
    assert not _sizes_of_steps(page)


# What an update prints of its secrets when files are added: the signing key only.
KEY_ONLY = {
    "recovery_meta": build_recovery_meta(
        passphrase=None, quorum_threshold=None, quorum_shares=None, signing_pub=b"\x31" * 32
    )
}


@pytest.mark.parametrize(
    ("origin", "changes"),
    (
        pytest.param("backup", {}, id="backup"),
        # Its checklist says where the passphrase is, which is the longest line that it can have.
        pytest.param("incremental", KEY_ONLY, id="incremental-without-its-passphrase"),
    ),
)
@pytest.mark.parametrize("paper", ("A4", "LETTER"))
def test_checklists_of_a_sentinel_recovery_document_are_evenly_spaced(
    printed, paper, origin, changes
):
    page, text = _first_page(*printed("sentinel", "recovery", paper, origin, **changes))
    assert ("every earlier update, and the passphrase" in text) == (changes is KEY_ONLY)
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


def test_warning_on_a_small_forge_sheet_stands_clear_of_the_typed_lines(printed):
    shard = ShardPosition(index=200, total=255, threshold=128)
    page, _ = _first_page(*printed("forge", "shard", "A5", "replacement", shard=shard))
    parts = {part.component_id.split("-0-")[-1]: part for part in page.components}
    warning, code = parts["replacement-warning"], parts["sheet-qr-image"]
    height = len(warning.text_lines) * warning.font_size_pt * 25.4 / 72 * 1.2
    # The typed lines can start right below the code.
    assert warning.rect.y_mm + height <= code.rect.bottom_mm - 1


@pytest.mark.parametrize("paper", PAPER_NAMES)
@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize(
    ("doc_type", "tested"),
    (("shard", "restored"), ("signing_key_shard", "recovered the signing key")),
)
def test_replacement_shards_print_the_warning_about_older_shards(
    printed, doc_type, tested, design, paper
):
    warning = (
        f"Do not destroy any older shard until you have {tested} once "
        "with the shards you will keep."
    )
    ordinary, text = _first_page(*printed(design, doc_type, paper, "backup"))
    assert "older shard" not in text

    inputs, result = printed(design, doc_type, paper, "replacement")
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="replacement shard")
    assert result.document_summary.page_count == 1
    replacement, text = _first_page(inputs, result)
    assert "replacement" in text.lower()
    assert text.count(warning) == 1
    assert not replacement.overflow_component_ids
    # The code and the lines to type keep their place and size.
    assert _code_and_lines(replacement) == _code_and_lines(ordinary)
