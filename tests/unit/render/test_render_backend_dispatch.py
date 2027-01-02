"""The input, measurement and printing entry points agree on paper and document support."""

from dataclasses import replace

import pytest

from ethernity.config import AppConfig
from ethernity.page_sizes import PaperSize
from ethernity.qr.codec import QrConfig
from ethernity.render.backend_dispatch import (
    plan_document_summary,
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.service import RenderService
from tests import TEST_ROOT
from tests.support.documents import document
from tests.support.samples import A4, A5, LETTER

# A design whose smallest page is 200 x 270 mm.
SEAL = str(TEST_ROOT / "fixtures/render/sample-designs/seal")


def test_main_document_requires_qr_rendering(tmp_path):
    inputs = document(tmp_path, "archive", "main")
    with pytest.raises(ValueError, match="requires QR rendering"):
        render_frames_to_pdf(replace(inputs, render_qr=False))


def test_configured_paper_is_normalized_and_cannot_be_overridden(tmp_path):
    service = RenderService(
        AppConfig(
            design_name="archive", paper_size="Letter", qr_config=QrConfig(), qr_chunk_size=400
        )
    )
    main = document(tmp_path, "archive", "main")
    inputs = service.qr_inputs(main.frames, main.output_path, origin=main.origin)
    assert inputs.page_size is LETTER
    assert inputs.context["paper_size"] == "LETTER"
    assert (LETTER.display_name, LETTER.width_mm, LETTER.height_mm) == ("Letter", 215.9, 279.4)
    assert service.base_context({"paper_size": " letter "})["paper_size"] == "LETTER"
    with pytest.raises(ValueError, match="cannot override configured paper size"):
        service.base_context({"paper_size": "A4"})


def test_render_inputs_reconcile_typed_paper_with_the_context(tmp_path, subtests):
    main = document(tmp_path, "archive", "main", paper=A5)
    assert main.page_size is A5 and main.context["paper_size"] == "A5"
    for named, paper in ((" letter ", LETTER), ("a5", A5), ("A4", A4), ("", A4), (None, A4)):
        with subtests.test(named=named):
            inputs = replace(main, context={"paper_size": named}, page_size=None)
            assert inputs.page_size is paper
            assert inputs.context["paper_size"] == paper.name
    with pytest.raises(ValueError, match="conflicts with context paper_size: 'A5' != 'A4'"):
        replace(main, context={"paper_size": "A4"})
    with pytest.raises(ValueError, match="registered paper sizes: A4, LETTER, A5"):
        replace(main, context={"paper_size": "LEGAL"}, page_size=None)


def test_unregistered_paper_cannot_enter_the_renderer(tmp_path, subtests):
    ways = {
        "inputs": lambda paper: document(tmp_path, "sentinel", "main", paper=paper),
        "codes": lambda paper: plan_qr_pages("sentinel", paper, "main"),
        "elements": lambda paper: plan_page_elements("sentinel", paper, "main"),
    }
    for named, paper in (
        ("LEGAL (215.900x355.600 mm)", PaperSize("LEGAL", "Legal", 215.9, 355.6, unit="in")),
        ("A4 (190.000x260.000 mm)", PaperSize("A4", "A4", 190, 260)),
        # Letter dimensions with the wrong unit.
        ("LETTER (215.900x279.400 mm)", PaperSize("LETTER", "Letter", 215.9, 279.4)),
    ):
        for way, ask in ways.items():
            with subtests.test(way=way, paper=named):
                with pytest.raises(ValueError) as refusal:
                    ask(paper)
                assert str(refusal.value) == (
                    f"not a registered paper size: {named}; "
                    "take one from PAPER_SIZES: A4, LETTER, A5"
                )


def test_printing_and_planning_enforce_the_design_minimum(tmp_path, subtests):
    # The sample-design suite prints both supported sizes.
    with pytest.raises(
        ValueError, match="outside the supported dimensions: design='seal'.*page=A5"
    ):
        render_frames_to_pdf(document(tmp_path, SEAL, "main", paper=A5))
    for paper in (A5, A4, LETTER):
        inputs = document(tmp_path, SEAL, "main", paper=paper)
        for action, args in (
            (plan_document_summary, (inputs,)),
            (plan_qr_pages, (SEAL, paper, "main")),
            (plan_page_elements, (SEAL, paper, "main")),
        ):
            with subtests.test(action=action.__name__, paper=paper.name):
                if paper is A5:
                    with pytest.raises(
                        ValueError, match="outside the supported dimensions: design='seal'.*page=A5"
                    ):
                        action(*args)
                else:
                    action(*args)
