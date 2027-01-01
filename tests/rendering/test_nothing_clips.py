"""No built-in document cuts text off or prints it over something else.

A printed PDF shows no backup name and no folder path. The inventory of a kit is the only
place that prints rows of text, and a backup fills it with names of its own, so the long
names and paths of this matrix are inventory rows that another caller could pass.
"""

from __future__ import annotations

import re
from contextlib import closing
from dataclasses import replace
from functools import cache
from itertools import combinations

import pytest
from pypdf import PdfReader

from ethernity.crypto.sharding import MAX_SHARES, split_passphrase
from ethernity.crypto.signing import DOC_HASH_LEN, ED25519_SEED_LEN, derive_public_key
from ethernity.render.backend_dispatch import (
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.checks import validate_fallback_text_in_pdf
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.layout_report import build_direct_layout_report
from ethernity.render.recovery_kit_index import build_recovery_kit_index_inventory_rows
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import (
    ComponentLayout,
    DocumentOrigin,
    FallbackSection,
    LayoutReport,
    PageLayout,
    RenderInputs,
    RenderRect,
    SeparationCheck,
)
from tests.support.documents import (
    assert_matches_plan,
    assert_page_roles,
    inside,
    layout_faults,
    overlap,
    sample_document,
    with_codes,
)
from tests.support.samples import A4, A5, LETTER, PAPERS, every_document

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

# The largest shards are checked with their QR codes in test_template_shards.
# The widest update titles are checked with their page labels in test_sheet_instructions.
LONG = ("recovery", "kit_index")
LONG_NAME = "Family archive of the household accounts and letters, second copy for the safe"
LONG_PATH = "/Users/archivist/Documents/Household Records/2026/Scanned Letters And Receipts/"
FREE_TEXT = {
    "long-names-and-paths": tuple(
        {
            "component_id": f"{LONG_NAME} {index:02d}",
            "detail": f"{LONG_PATH * 3}volume {index:02d}",
            "status": "Generated and checked",
        }
        for index in range(6)
    ),
    "long-paths": tuple(
        {
            "component_id": f"SHARD-{index:02d}",
            "detail": f"{LONG_NAME}, kept in {LONG_PATH * 3}volume {index:02d}",
            "status": "Generated and checked",
        }
        for index in range(1, 7)
    ),
    "no-break": ({"component_id": "K" * 60, "detail": "x" * 400, "status": "S" * 40},),
}
# Rows with a name or a status too long for its one line in the table of A4 and Letter:
# they are refused there. The compact layout, which only A5 has, prints every row.
ONE_LINE_NAMES = ("long-names-and-paths", "no-break")


@cache
def _largest_inventory():
    """Return the rows of a backup with the most shards of both kinds."""
    seed = b"\x07" * ED25519_SEED_LEN
    shards = split_passphrase(
        "alpha bravo charlie",
        threshold=200,
        shares=MAX_SHARES,
        doc_hash=b"\x11" * DOC_HASH_LEN,
        sign_priv=seed,
        sign_pub=derive_public_key(seed),
    )
    rows = build_recovery_kit_index_inventory_rows(
        shard_payloads=shards,
        signing_key_shard_payloads=shards,
        recovery_document_has_passphrase=False,
    )
    return tuple(rows)


def _long_values(tmp_path, design, kind, size):
    """Return the inputs of one document with the longest values that it accepts."""
    made = sample_document(tmp_path / "document.pdf", design, kind, size)
    if kind == "recovery":
        frame = replace(made.frames[1], data=b"q" * 12_000)
        meta = build_recovery_meta(
            passphrase=" ".join(f"word{index}" for index in range(700)),
            quorum_threshold=200,
            quorum_shares=MAX_SHARES,
            signing_pub=b"\x31" * 32,
        )
        return replace(
            made,
            frames=(made.frames[0], frame),
            fallback_sections=(made.fallback_sections[0], FallbackSection("MAIN FRAME", frame)),
            recovery_meta=meta,
            origin=DocumentOrigin("extension", extension_index=127, root_doc_id="ab" * 8),
        )
    assert kind == "kit_index"
    return replace(made, context={**made.context, "inventory_rows": _largest_inventory()})


def _planned_layout(inputs: RenderInputs) -> LayoutReport:
    with closing(build_document_surface(inputs)) as surface:
        return build_direct_layout_report(plan_document(surface, inputs).page_plans)


@pytest.mark.parametrize("design,kind,size", every_document(kinds=LONG, papers=PAPERS))
def test_long_values_are_printed_whole(tmp_path, design, kind, size):
    inputs = _long_values(tmp_path, design, kind, size)
    result = render_frames_to_pdf(inputs)
    assert layout_faults(result.layout_report) == []
    if kind == "recovery":
        validate_fallback_text_in_pdf(
            document_label=kind,
            reader=PdfReader(inputs.output_path),
            fallback_sections=inputs.fallback_sections,
            fallback_summary=result.fallback_summary,
        )
    else:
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


def _corners(squares):
    """Return where QR codes start and how wide they are, in one order."""
    return sorted((square.x_mm, square.y_mm, square.width_mm) for square in squares)


def _code_pages():
    # Check every first spill. For single codes and three-digit labels, exercise
    # full, compact, and unequal first/continuation grids on all three papers.
    grids = {("archive", A4), ("forge", LETTER), ("sentinel", A4), ("sentinel", A5)}
    for case in every_document(kinds=("main", "kit"), papers=PAPERS):
        design, _, paper = case.values
        yield pytest.param(*case.values, "first-spill", id=f"{case.id}-first-spill")
        if (design, paper) in grids:
            for load in ("one", "many"):
                yield pytest.param(*case.values, load, id=f"{case.id}-{load}")


@pytest.mark.parametrize("design,kind,size,load", tuple(_code_pages()))
def test_pages_of_codes_are_printed_whole(tmp_path, design, kind, size, load, subtests):
    pages = plan_qr_pages(design, size, kind)
    first = pages.first.capacity
    # Check the first spill separately. A long document also needs three-digit code labels.
    count = {"one": 1, "first-spill": first + 1, "many": 120}[load]
    if load == "first-spill":
        assert pages.split(count) == (first, 1)

    inputs = with_codes(sample_document(tmp_path / "document.pdf", design, kind, size), count)
    if load == "one":
        result = render_frames_to_pdf(inputs)
        assert_matches_plan(inputs, result)
        layout = result.layout_report
    else:
        layout = _planned_layout(inputs)

    if load == "first-spill" and size in (A4, A5):
        with subtests.test("page elements and roles"):
            assert_page_roles(inputs, layout, count)

    held = []
    for number, sheet in enumerate(layout.pages, 1):
        printed = [part.rect for part in sheet.components if part.component_type == "image"]
        held.append(len(printed))
        assert all(inside(rect, sheet.rect, 0) for rect in printed)
        assert not any(overlap(a, b) for a, b in combinations(printed, 2))
        assert _corners(printed) == [
            pytest.approx(corner) for corner in _corners(pages.squares(number, count))
        ]
    assert sum(held) == count
    assert pages.page_count(count) == len(held)
    assert held == [*pages.split(count), *[0] * pages.trailing]
    assert layout_faults(layout) == []


@pytest.mark.parametrize("rows", tuple(FREE_TEXT))
@pytest.mark.parametrize("design,kind,size", every_document(kinds=("kit_index",), papers=(A4, A5)))
def test_free_text_is_printed_whole_or_refused_by_name(tmp_path, design, kind, size, rows):
    made = sample_document(tmp_path / "document.pdf", design, kind, size)
    inputs = replace(made, context={**made.context, "inventory_rows": FREE_TEXT[rows]})
    if rows in ONE_LINE_NAMES and size != A5:
        with pytest.raises(ValueError, match=r"p1-inventory-0-inventory-(component|status)-0"):
            _planned_layout(inputs)
        return

    assert layout_faults(_planned_layout(inputs)) == []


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
        "page 1: p1-name lies over p1-note",
        "page 1: p1-name crosses p1-row-rule",
        "page 1: p1-note lies over p1-code",
        "page 1: p1-note crosses p1-row-rule",
        "page 1: p1-out-of-card crosses the border of p1-card",
        "page 1: p1-strike is painted over p1-code-2",
        "page 1: p1-code-2 crosses the border of p1-cover",
        "page 1: p1-cover is painted over p1-code-2",
        "page 1: p1-on-grid crosses p1-grid-y-1",
        "page 1: p1-patch is painted over p1-on-grid",
        "page 1: p1-dot is painted over p1-on-grid",
        "page 1: p1-grid-y-1 is painted over p1-code-3",
    ]
