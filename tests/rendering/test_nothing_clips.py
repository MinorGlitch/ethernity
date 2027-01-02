"""No built-in document cuts text off or prints it over something else.

A printed PDF shows no backup name and no folder path. The inventory of a kit is the only
place that prints rows of text, and a backup fills it with names of its own, so the long
names and paths of this matrix are inventory rows that another caller could pass.
"""

from __future__ import annotations

import re
from dataclasses import replace
from itertools import combinations

import pytest
from pypdf import PdfReader

from ethernity.crypto.sharding import MAX_SHARES
from ethernity.render.backend_dispatch import (
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.checks import extract_pdf_text
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import (
    ComponentLayout,
    DocumentOrigin,
    LayoutReport,
    PageLayout,
    RenderRect,
    SeparationCheck,
)
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import (
    assert_page_roles,
    document,
    inside,
    inventory_context,
    lay_out_document,
    layout_faults,
    overlap,
    sample_document,
    sides,
    with_codes,
)
from tests.support.samples import A4, A5, DESIGNS, LETTER, PAPERS, every_document, paper_id

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

# The largest shards are checked with their QR codes in test_template_shards.
# The widest update titles are checked with their page labels in test_sheet_instructions.
LONG_NAME = "Family archive of the household accounts and letters, second copy for the safe"
LONG_PATH = "/Users/archivist/Documents/Household Records/2026/Scanned Letters And Receipts/"
FREE_TEXT = {
    "long-names-and-paths": tuple(
        {
            "component_id": f"{LONG_NAME} {index:02d}",
            "detail": f"{LONG_PATH * 3}volume {index:02d}",
        }
        for index in range(6)
    ),
    "long-paths": tuple(
        {
            "component_id": f"SIGNING-SHARD-{index}",
            "detail": f"{LONG_NAME}, kept in {LONG_PATH * 3}volume {index:02d}",
        }
        for index in range(MAX_SHARES - 5, MAX_SHARES + 1)
    ),
    "no-break": ({"component_id": "K" * 60, "detail": "x" * 400},),
}
# Rows with a name too long for its one line in the table of A4 and Letter:
# they are refused there. The compact layout, which only A5 has, prints every row.
ONE_LINE_NAMES = ("long-names-and-paths", "no-break")


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", PAPERS, ids=paper_id)
def test_literal_passphrase_continues_without_loss(tmp_path, design, size):
    # Exercise multiple fallback sections and a long continuation together once.
    # Elsewhere a short frame leaves the page break up to the passphrase.
    stress = design == "forge" and size == A4
    made = (
        sample_document(tmp_path / "guide.pdf", design, "recovery", size)
        if stress
        else document(tmp_path, design, "recovery", paper=size)
    )
    inputs = replace(
        made,
        recovery_meta=build_recovery_meta(
            passphrase=" ".join(f"word{index}" for index in range(700 if stress else 300)),
            quorum_threshold=200,
            quorum_shares=MAX_SHARES,
            signing_pub=b"\x31" * 32,
        ),
        origin=made.origin
        if stress
        else DocumentOrigin("extension", extension_index=127, root_doc_id="ab" * 8),
    )
    result = render_frames_to_pdf(inputs)
    assert layout_faults(result.layout_report) == []
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="recovery")
    passphrase_pages = {
        page.page_number
        for page in result.layout_report.pages
        for part in page.components
        if part.text_metadata
        and part.text_metadata.role == "recovery_passphrase"
        and part.text_metadata.print_mode == "literal"
    }
    assert len(passphrase_pages) > 1


# Both full-size templates and the compact inventory. Every paper also gets a
# wrapped inventory below, including the longest signing-shard identifier.
@pytest.mark.parametrize(
    "design,size", [("forge", A4), ("sentinel", LETTER), ("forge", A5)], ids=paper_id
)
def test_maximum_inventory_prints_every_id_in_order(tmp_path, design, size):
    made = sample_document(tmp_path / "index.pdf", design, "kit_index", size)
    inventory = inventory_context(passphrases=MAX_SHARES, signing_keys=MAX_SHARES)
    inputs = replace(made, context={**made.context, **inventory})
    result = render_frames_to_pdf(inputs)
    assert layout_faults(result.layout_report) == []
    ids = [
        line
        for page in PdfReader(inputs.output_path).pages
        for line in page.extract_text().splitlines()
        if re.fullmatch(r"[A-Z-]+-\d+", line)
    ]
    assert ids == [
        "QR-DOC-01",
        "RECOVERY-DOC-01",
        *(f"SHARD-{number:02d}" for number in range(1, MAX_SHARES + 1)),
        *(f"SIGNING-SHARD-{number:02d}" for number in range(1, MAX_SHARES + 1)),
    ]


# First and continuation capacities on A4 and Letter. The compact cards fit
# four per page, except for the first page of a Sentinel backup.
CAPACITIES = {
    "archive": {"main": (12, 12), "kit": (12, 12)},
    "forge": {"main": (9, 9), "kit": (6, 6)},
    "ledger": {"main": (12, 12), "kit": (12, 12)},
    "maritime": {"main": (12, 12), "kit": (12, 12)},
    "sentinel": {"main": (4, 9), "kit": (9, 9)},
}


def _code_pages():
    # Check every first spill. For single codes and three-digit labels, exercise
    # full, compact, and unequal first/continuation grids on all three papers.
    assert set(CAPACITIES) == set(DESIGNS)
    grids = {("archive", A4), ("forge", LETTER), ("sentinel", A4), ("sentinel", A5)}
    for case in every_document(kinds=("main", "kit"), papers=PAPERS):
        design, _, paper = case.values
        yield pytest.param(*case.values, "first-spill", id=f"{case.id}-first-spill")
        if (design, paper) in grids:
            for load in ("one", "many"):
                yield pytest.param(*case.values, load, id=f"{case.id}-{load}")


@pytest.mark.parametrize("design,kind,size,load", tuple(_code_pages()))
def test_pages_of_codes_are_printed_whole(tmp_path, design, kind, size, load):
    pages = plan_qr_pages(design, size, kind)
    first, later = CAPACITIES[design][kind]
    if size == A5:
        first, later = (3, 4) if (design, kind) == ("sentinel", "main") else (4, 4)
    # Check the first spill separately. A long document also needs three-digit code labels.
    count = {"one": 1, "first-spill": first + 1, "many": 120}[load]
    if load == "first-spill":
        assert (pages.first.capacity, pages.later.capacity) == (first, later)
        assert pages.split(first) == (first,)
        assert pages.split(count) == (first, 1)

    inputs = with_codes(sample_document(tmp_path / "document.pdf", design, kind, size), count)
    if load == "one":
        result = render_frames_to_pdf(inputs)
        validate_rendered_pdf_document(inputs=inputs, result=result, document_label=kind)
        layout = result.layout_report
    else:
        layout = lay_out_document(inputs).report

    if load == "first-spill" and size in (A4, A5):
        assert_page_roles(inputs, layout, count)

    held = []
    for number, sheet in enumerate(layout.pages, 1):
        printed = [part.rect for part in sheet.components if part.component_type == "image"]
        held.append(len(printed))
        assert all(inside(rect, sheet.rect, 0) for rect in printed)
        assert not any(overlap(a, b) for a, b in combinations(printed, 2))
        for actual, planned in zip(printed, pages.squares(number, count), strict=True):
            assert sides(actual) == pytest.approx(sides(planned))
    assert sum(held) == count
    assert pages.page_count(count) == len(held)
    assert held == [*pages.split(count), *[0] * pages.trailing]
    assert layout_faults(layout) == []


@pytest.mark.parametrize("design", ("forge", "sentinel"))
@pytest.mark.parametrize(
    "size,rows",
    [
        pytest.param(size, rows, id=f"{size.name}-{rows}")
        for size in PAPERS
        for rows in FREE_TEXT
        if size != LETTER or rows == "long-paths"
    ],
)
def test_free_text_is_printed_whole_or_refused_by_name(tmp_path, design, size, rows):
    made = sample_document(tmp_path / "document.pdf", design, "kit_index", size)
    inputs = replace(made, context={**made.context, "inventory_rows": FREE_TEXT[rows]})
    if rows in ONE_LINE_NAMES and size != A5:
        with pytest.raises(ValueError, match=r"p1-inventory-0-inventory-component-0"):
            lay_out_document(inputs)
        return

    result = render_frames_to_pdf(inputs)
    assert layout_faults(result.layout_report) == []
    if rows == "long-paths":
        assert len(result.layout_report.pages) > 1
        if design == "forge" and size in (A4, A5):
            validate_rendered_pdf_document(
                inputs=inputs,
                result=result,
                document_label="inventory",
                expected_text=tuple(row["component_id"] for row in FREE_TEXT[rows]),
            )
    # Wrapping can insert line breaks even inside a single long word.
    printed = "".join(extract_pdf_text(PdfReader(inputs.output_path)).split())
    for row in FREE_TEXT[rows]:
        for field in ("component_id", "detail"):
            expected = "".join(row[field].split())
            _, found, printed = printed.partition(expected)
            assert found, expected


def test_faults_are_found_in_a_layout_report():
    def part(name, kind, box, used=None):
        return ComponentLayout(
            name, RenderRect(*box), RenderRect(*used) if used else None, component_type=kind
        )

    parts = (
        part("p1-grid-x-0", "line", (0, 11, 100, 0.2)),
        part("p1-name", "text", (10, 10, 30, 5), (10, 10, 45, 5)),
        part("p1-note", "text", (10, 12, 30, 5), (10, 12, 20, 5)),
        part("p1-code", "image", (10, 15.5, 20, 20)),
        part("p1-row-rule", "rule", (0, 13, 100, 0.2)),
        part("p1-edge", "text", (90, 90, 20, 5), (90, 90, 20, 5)),
        part("p1-card", "panel", (5, 40, 40, 20)),
        part("p1-in-card", "text", (10, 42, 30, 5), (10, 42, 20, 5)),
        part("p1-out-of-card", "text", (10, 56, 30, 5), (10, 56, 20, 5)),
        part("p1-under-code", "panel", (50, 40, 30, 30)),
        part("p1-code-2", "image", (55, 45, 20, 20)),
        part("p1-strike", "rule", (50, 55, 30, 0.3)),
        part("p1-cover", "panel", (60, 50, 30, 30)),
        part("p1-grid-y-0", "rule", (0, 82, 100, 0.2)),
        part("p1-on-grid", "text", (10, 80, 30, 5), (10, 80, 20, 5)),
        part("p1-code-3", "image", (55, 80.5, 10, 10)),
        part("p1-grid-y-1", "rule", (0, 84, 100, 0.2)),
        part("p1-patch", "panel", (5, 78, 40, 10)),
        part("p1-dot", "ellipse", (12, 81, 2, 2)),
    )
    page = PageLayout(
        page_number=1,
        rect=RenderRect(0, 0, 100, 100),
        component_ids=tuple(part.component_id for part in parts),
        overflow_component_ids=("p1-title",),
        out_of_bounds_component_ids=("p1-stamp",),
        separation_constraints=(SeparationCheck("gap", "p1-a", "p1-b", 1, 0, 1, False),),
        components=parts,
    )

    assert layout_faults(LayoutReport("direct_pdf", 1, (page,))) == [
        "page 1: p1-title overflows its box",
        "page 1: p1-stamp leaves the page",
        "page 1: p1-a is not apart from p1-b",
        "page 1: p1-name prints outside its box",
        "page 1: p1-edge prints outside the page",
        "page 1: p1-name crosses p1-row-rule",
        "page 1: p1-note crosses p1-row-rule",
        "page 1: p1-out-of-card crosses the border of p1-card",
        "page 1: p1-strike is painted over p1-code-2",
        "page 1: p1-code-2 crosses the border of p1-cover",
        "page 1: p1-cover is painted over p1-code-2",
        "page 1: p1-on-grid crosses p1-grid-y-1",
        "page 1: p1-patch is painted over p1-on-grid",
        "page 1: p1-dot is painted over p1-on-grid",
        "page 1: p1-grid-y-1 is painted over p1-code-3",
        "page 1: p1-name (text) intersects p1-note (text)",
        "page 1: p1-note (text) intersects p1-code (image)",
    ]
