"""The kit guide keeps the same usable instructions across designs and page sizes."""

import re

import pytest

from ethernity.render.copy_catalog import build_copy_bundle, build_instruction_copy
from tests.support.samples import DESIGNS, PAPER_NAMES

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_kit_reserves_the_final_page_for_reconstruction_steps(printed_sample, design, paper):
    sample = printed_sample(design, "kit", paper)
    guide = sample.result.layout_report.pages[-1]
    text = " ".join(line.text for part in guide.components for line in part.text_lines)
    copy = build_copy_bundle(doc_type="kit", context={})
    compact = paper == "A5"
    cards = design in ("archive", "ledger", "maritime")
    if cards:
        _check_code_pages(sample, design)
        assert len(re.findall(r"\bPAGE \d+ / \d+\b", text.upper())) == 1
        assert "8888888888888888" not in text
    else:
        assert "HOW TO REBUILD THE RECOVERY KIT" in sample.texts[-1]
        assert "TROUBLESHOOTING" in sample.texts[-1]

    if compact:
        _check_compact_steps(guide, text, copy, cards)
        return

    sections = ["scan_steps", "open_steps", "help_steps"]
    if cards:
        sections.extend(("verify", "storage", "security"))
        for index in range(6) if design == "archive" else (0, 2, 4, 5):
            assert copy["guide_checklist"][index] in text
    for key in sections:
        for line in copy[f"guide_{key}"]:
            assert line in text
    if design in ("archive", "forge", "sentinel"):
        body = [
            part
            for part in guide.components
            if re.search(r"-(info|summary)-body-\d-\d$", part.component_id)
        ]
        assert len(body) == 6 and len({part.font_size_pt for part in body}) == 1
        assert not any(part.overflow for part in body)


def _check_compact_steps(guide, text, copy, cards):
    if cards:
        assert_compact_cards_contain_their_text(guide)
        for key, value in copy.items():
            if key.startswith("guide_") and isinstance(value, str):
                assert text.count(value) == 1
    else:
        for line in build_instruction_copy(doc_type="kit", context={}).lines:
            assert line in text
        assert copy["guide_help_parts"] in text


def _check_code_pages(sample, design):
    for text in sample.texts:
        assert "8888888888888888" not in text and "CREATED" not in text.upper()
        assert "Browser app that restores your backup" not in text
        if design == "archive":
            assert "DOC ID" not in text and "DOCUMENT ID" not in text
            assert text.count("PAGE ") == 1
    assert "REBUILD THE RECOVERY KIT" in sample.texts[-1]
    if design == "archive":
        titles = (
            ("IF IT DOES NOT OPEN", "1. SCAN AND SAVE", "2. OPEN AND RECOVER")
            if sample.inputs.page_size.name == "A5"
            else ("TROUBLESHOOTING", "SCAN AND SAVE", "OPEN THE KIT")
        )
        for title in titles:
            assert title in sample.texts[-1]

    pages = sample.result.layout_report.pages
    first = pages[0]
    title = next(c.rect for c in first.components if c.component_id.endswith("-title"))
    divider = next(c.rect for c in first.components if c.component_id.endswith("-divider"))
    grids = [[c.rect for c in page.components if c.component_type == "image"] for page in pages]
    above = divider.y_mm - title.bottom_mm
    below = min(r.y_mm for r in grids[0]) - divider.bottom_mm
    if design == "archive":
        assert 0 < above <= 4 and 0 < below <= 10
    else:
        assert 0 < above < 4 and 0 < below < 10
    assert grids[1] == grids[0][: len(grids[1])]
    for page, grid in zip(pages, grids, strict=True):
        if grid:
            assert not any("instructions" in c.component_id for c in page.components)


CARD_TEXTS = {
    "scan": ("scan-heading", "scan", "paste", "save"),
    "open": ("open-heading", "open", "offline"),
    "help": ("help-heading", "text", "parts", "browser"),
    "keep": ("keep-heading", "keep"),
}


def assert_compact_cards_contain_their_text(guide):
    panels = []
    by_id = {c.component_id: c for c in guide.components}
    prefix = next(iter(by_id)).split("-")[0]
    for name, texts in CARD_TEXTS.items():
        panel = by_id[f"{prefix}-guide-0-{name}-card-0-panel"].rect
        contents = [by_id[f"{prefix}-guide-0-{key}"] for key in texts]
        for content in contents:
            used = content.used_rect
            assert used is not None
            assert panel.x_mm < used.x_mm
            assert panel.y_mm < used.y_mm
            assert used.right_mm < panel.right_mm
            assert used.bottom_mm < panel.bottom_mm
        panels.append(panel)
    for index, panel in enumerate(panels):
        for other in panels[index + 1 :]:
            assert (
                panel.right_mm <= other.x_mm
                or other.right_mm <= panel.x_mm
                or panel.bottom_mm <= other.y_mm
                or other.bottom_mm <= panel.y_mm
            )
    footer = next(c.rect for c in guide.components if c.component_id.endswith("-footer-rule"))
    assert max(p.bottom_mm for p in panels) + 2 < footer.y_mm
