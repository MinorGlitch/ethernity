"""Design samples show the chosen layout and identify themselves as samples."""

import os
from pathlib import Path

import pytest
from pypdf import PdfReader

from ethernity.app.desk.printing.design_preview import create_design_preview
from ethernity.page_sizes import resolve_paper_size


@pytest.mark.parametrize(
    ("design", "heading"), [("archive", "CREATED (UTC)"), ("sentinel", "HOW TO RESTORE")]
)
def test_preview_shows_the_selected_design_on_small_paper(
    tmp_path: Path, design: str, heading: str
) -> None:
    paper = resolve_paper_size("A5")
    path = create_design_preview(design, paper, tmp_path)
    (page,) = PdfReader(path).pages
    text = page.extract_text()
    assert heading in text
    assert "SAMPLE - NOT A BACKUP" in text
    assert float(page.mediabox.width) == pytest.approx(paper.width_mm * 72 / 25.4, abs=0.1)
    assert float(page.mediabox.height) == pytest.approx(paper.height_mm * 72 / 25.4, abs=0.1)
    assert list(tmp_path.iterdir()) == [path]


def test_an_open_preview_is_reused_without_rewriting_it(tmp_path: Path) -> None:
    paper = resolve_paper_size("A4")
    path = create_design_preview("archive", paper, tmp_path)
    os.utime(path, (1, 1))
    before = path.stat().st_mtime_ns
    with path.open("rb") as opened:
        original = opened.read()
        assert create_design_preview("archive", paper, tmp_path) == path
        assert path.stat().st_mtime_ns == before
        assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_failed_preview_leaves_no_partial_files(tmp_path) -> None:
    with pytest.raises(ValueError):
        create_design_preview("not-a-design", resolve_paper_size("A4"), tmp_path)
    assert not list(tmp_path.iterdir())
