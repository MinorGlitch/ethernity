"""The instructions on a sheet are readable on every paper."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from scripts.render_visual_baselines import VisualBaselineCase, build_sample_inputs

from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.types import DocumentOrigin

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
}


def _first_page(tmp_path, design, doc_type, paper, **changes):
    case = VisualBaselineCase(design, doc_type, paper)
    inputs = replace(build_sample_inputs(case, tmp_path / "sheet.pdf"), **changes)
    return render_frames_to_pdf(inputs).layout_report.pages[0]


@pytest.mark.parametrize("origin", ORIGINS)
@pytest.mark.parametrize("paper", PAPERS)
@pytest.mark.parametrize("design", ("forge", "sentinel"))
def test_steps_of_a_main_document_have_one_text_size(tmp_path, design, paper, origin):
    page = _first_page(tmp_path, design, "main", paper, origin=ORIGINS[origin])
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
