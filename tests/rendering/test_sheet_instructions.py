"""The instructions on a sheet are readable on every paper."""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import pairwise

import pytest

from ethernity.encoding.framing import FrameType
from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.fallback_labels import AUTH_FALLBACK_LABEL, MAIN_FALLBACK_LABEL
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, FallbackSection
from tests.support.documents import document, printed_pages, sample_document
from tests.support.samples import A4, A5, DESIGNS, PAPERS, paper_id

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

UPDATES_TO_KEEP = {
    UpdateMode.CUMULATIVE: "original backup and this update. you need no earlier update",
    UpdateMode.INCREMENTAL: "original backup and every update through this one",
}


def _check_steps(page, design, size):
    sizes = [
        part.font_size_pt
        for part in page.components
        if re.search(r"-(directive-text|step)-\d$", part.component_id)
    ]
    if design == "forge" and size == A5:
        assert not sizes
    else:
        assert len(sizes) >= 3
        assert len(set(sizes)) == 1


def _check_sentinel_lists(page, text, *, update):
    assert ("every earlier update, and the passphrase" in text) == update
    parts = {part.component_id.split("-0-0-")[-1]: part for part in page.components}
    sizes = set()
    for checklist in ("workspace", "completion"):
        lines = [parts[f"{checklist}-line-{index}"] for index in range(3)]
        gaps = [lower.rect.y_mm - upper.rect.bottom_mm for upper, lower in pairwise(lines)]
        assert gaps == pytest.approx([1.5, 1.5])
        assert not any(line.overflow for line in lines)
        sizes.update(line.font_size_pt for line in lines)
    assert len(sizes) == 1


@pytest.mark.parametrize("design", ("forge", "sentinel"))
@pytest.mark.parametrize("size", PAPERS, ids=paper_id)
def test_steps_of_a_main_document_have_one_text_size(printed_sample, design, size):
    sample = printed_sample(design, "main", size)
    _check_steps(sample.result.layout_report.pages[0], design, size)


@pytest.mark.parametrize("paper", ("A4", "LETTER"))
@pytest.mark.xdist_group("sentinel")
def test_checklists_of_a_sentinel_recovery_document_are_evenly_spaced(printed_sample, paper):
    sample = printed_sample("sentinel", "recovery", paper)
    text = " ".join(sample.texts[0].split())
    _check_sentinel_lists(sample.result.layout_report.pages[0], text, update=False)


def _check_update(inputs, texts):
    """The first page explains what to keep. Every page identifies both documents."""
    pages = [text.lower() for text in texts]
    origin = inputs.origin
    assert UPDATES_TO_KEEP[origin.update_mode] in pages[0]
    for number, text in enumerate(pages, 1):
        assert f"update {origin.extension_index:02d}" in text, number
        assert f"original backup id: {origin.root_doc_id}" in text, number
        assert "update id" in text, number
        assert inputs.frames[0].doc_id.hex() in text, number
    return pages[0]


def _origins():
    for paper in (A4, A5):
        yield pytest.param(paper, DocumentOrigin("rebuilt_backup"), id=f"rebuilt-{paper.name}")
    for mode in UpdateMode:
        origin = DocumentOrigin(
            "extension", extension_index=2, update_mode=mode, root_doc_id="11" * 8
        )
        for paper in PAPERS:
            yield pytest.param(paper, origin, id=f"{mode.value}-{paper.name}")


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size,origin", tuple(_origins()))
def test_main_titles_and_update_notes_fit_on_every_page(tmp_path, design, size, origin):
    if origin.update_mode == UpdateMode.CUMULATIVE:
        # The longest dependency notice and a three-digit number must fit together.
        inputs = sample_document(tmp_path / "main.pdf", design, "main", size)
        origin = replace(origin, extension_index=127, root_doc_id="ab" * 8)
    else:
        inputs = document(tmp_path, design, "main", paper=size)
        frames = tuple(replace(inputs.frames[0], index=i, total=14) for i in range(14))
        inputs = replace(inputs, frames=frames)
    inputs = replace(inputs, origin=origin)
    layout, texts = printed_pages(inputs)
    pages = layout.pages
    assert len(pages) > 1
    if origin.kind == "rebuilt_backup":
        for number, text in enumerate(texts, 1):
            assert "rebuilt backup" in text.lower(), number
    else:
        text = _check_update(inputs, texts)
        if design == "archive" and origin.update_mode == UpdateMode.CUMULATIVE:
            instructions = next(
                c for c in pages[0].components if c.component_id.endswith("-instructions")
            )
            divider = next(
                c for c in pages[0].components if c.component_id.endswith(("-qr-rule", "-divider"))
            )
            assert instructions.rect.bottom_mm < divider.rect.y_mm
            assert "keep the original backup and this update. you need no earlier update." in text
            assert "scan every qr code" in text
            assert "you also need the passphrase. the original backup says how to get it." in text
        if design in ("forge", "sentinel"):
            _check_steps(pages[0], design, size)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
def test_rebuilt_recovery_title_fits_with_quorum_and_key(tmp_path, design, size):
    inputs = document(tmp_path, design, "recovery", paper=size, phrase=None)
    inputs = replace(inputs, origin=DocumentOrigin("rebuilt_backup"))
    _, texts = printed_pages(inputs)
    assert "rebuilt backup" in texts[0].lower()
    assert "2 of 3" in texts[0]
    assert "31" * 32 in texts[0].replace(" ", "")


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", PAPERS, ids=paper_id)
@pytest.mark.parametrize("mode", UpdateMode)
def test_update_recovery_prints_dependencies_with_just_the_key(tmp_path, design, size, mode):
    """Add files prints the key alone, with an authentication frame and a main frame."""
    inputs = document(tmp_path, design, "recovery", paper=size)
    frame = replace(inputs.frames[0], doc_id=b"\x55" * 8)
    inputs = replace(
        inputs,
        frames=(frame,),
        origin=DocumentOrigin(
            "extension", extension_index=3, update_mode=mode, root_doc_id="0123456789abcdef"
        ),
        # The renderer must get the document ID from the frame.
        context={},
        recovery_meta=build_recovery_meta(
            passphrase=None,
            quorum_threshold=None,
            quorum_shares=None,
            signing_pub=b"\x31" * 32,
            quorum_label="Root Backup Recovery",
        ),
        fallback_sections=(
            FallbackSection(AUTH_FALLBACK_LABEL, replace(frame, frame_type=FrameType.AUTH)),
            FallbackSection(MAIN_FALLBACK_LABEL, frame),
        ),
    )
    layout, texts = printed_pages(inputs)
    first = _check_update(inputs, texts)
    assert "31" * 32 in first.replace(" ", "")
    if design == "sentinel" and size != A5 and mode == UpdateMode.INCREMENTAL:
        _check_sentinel_lists(layout.pages[0], first, update=True)
