"""No built-in document cuts text off or prints it over something else.

A printed PDF shows no backup name and no folder path. The inventory of a kit is the only
place that prints rows of text, and a backup fills it with names of its own, so the long
names and paths of this matrix are inventory rows that another caller could pass.
"""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from functools import cache
from itertools import combinations

import pytest
from pypdf import PdfReader

from ethernity.core.bounds import MAX_SHARD_CBOR_BYTES
from ethernity.crypto.sharding import MAX_SHARES, split_passphrase
from ethernity.crypto.signing import DOC_HASH_LEN, ED25519_SEED_LEN, derive_public_key
from ethernity.formats.extension_mode import UpdateMode
from ethernity.render.backend_dispatch import (
    plan_document_summary,
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.checks import validate_fallback_text_in_pdf
from ethernity.render.recovery_kit_index import build_recovery_kit_index_inventory_rows
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, FallbackSection, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import (
    assert_printed_elements,
    parts_of_pages,
    sample_document,
    with_codes,
    words_of,
)
from tests.support.samples import (
    A4,
    A5,
    PAPERS,
    SHARD_KINDS,
    TYPED_KINDS,
    every_document,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

# The documents that print values of a backup. A kit is the same for every backup.
LONG = ("main", *TYPED_KINDS, "kit_index")
# How many QR codes a backup or a kit is printed with; a page is the first page of the document.
CODES = ("one", "a-page-and-one", "120")
# Patterns that a design draws behind its text on purpose: no fault while they are painted first.
BACKGROUNDS = ("-grid-x-", "-grid-y-", "-sheet-hatch-")
# What is drawn with a fill or a stroke and has no text of its own.
SHAPES = ("rule", "line", "panel", "ellipse", "path")
SLACK_MM = 0.05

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
    if kind in SHARD_KINDS:
        frame = replace(made.frames[0], data=b"s" * MAX_SHARD_CBOR_BYTES)
        return replace(
            made,
            frames=(frame,),
            fallback_sections=(FallbackSection(made.fallback_sections[0].label, frame),),
            shard=ShardPosition(index=MAX_SHARES, total=MAX_SHARES, threshold=200),
        )
    if kind == "kit_index":
        return replace(made, context={**made.context, "inventory_rows": _largest_inventory()})
    assert kind == "main"
    return replace(
        made,
        origin=DocumentOrigin(
            "extension",
            extension_index=127,
            root_doc_id="ab" * 8,
            # What it says of the other updates to keep takes more words than an incremental one.
            update_mode=UpdateMode.CUMULATIVE,
        ),
    )


def _layout(tmp_path, inputs):
    return _printed(tmp_path, inputs)[1]


def _printed(tmp_path, inputs):
    """Print a document and return what the renderer answers with the layout of its pages."""
    report = tmp_path / "layout.json"
    result = render_frames_to_pdf(replace(inputs, layout_debug_json_path=report))
    return result, json.loads(report.read_text())


def _inside(inner, outer, slack=SLACK_MM):
    return (
        inner["x_mm"] >= outer["x_mm"] - slack
        and inner["y_mm"] >= outer["y_mm"] - slack
        and inner["right_mm"] <= outer["right_mm"] + slack
        and inner["bottom_mm"] <= outer["bottom_mm"] + slack
    )


def _overlap(first, second):
    width = min(first["right_mm"], second["right_mm"]) - max(first["x_mm"], second["x_mm"])
    height = min(first["bottom_mm"], second["bottom_mm"]) - max(first["y_mm"], second["y_mm"])
    return width > SLACK_MM and height > SLACK_MM


def _page_faults(page):
    """Yield what one page cuts off or prints over something else."""
    yield from (f"{name} overflows its box" for name in page["overflow_component_ids"])
    yield from (f"{name} leaves the page" for name in page["out_of_bounds_component_ids"])
    for check in page["separation_constraints"]:
        if not check["satisfied"]:
            yield f"{check['first_region_id']} is not apart from {check['second_region_id']}"

    texts = [part for part in page["components"] if part.get("used_rect")]
    for part in texts:
        if not _inside(part["used_rect"], part["rect"]):
            yield f"{part['component_id']} prints outside its box"
        if not _inside(part["used_rect"], page["rect"], 0):
            yield f"{part['component_id']} prints outside the page"
    yield from _printed_over(page["components"])


def _printed_over(parts):
    """Yield each text that lies over another text, an image or a rule or across a border.

    A panel has a border, drawn or not: a text or a QR code is inside it or outside it. The
    parts are in the order they are painted, so a shape that follows a QR code or a text and
    reaches into it is painted over it.
    """
    printed, shapes = [], []
    for order, part in enumerate(parts):
        name, kind = part["component_id"], part["component_type"]
        if kind == "image" or part.get("used_rect"):
            printed.append((name, kind == "image", part.get("used_rect", part["rect"]), order))
        elif kind in SHAPES:
            shapes.append((name, kind, part["rect"], order))

    for index, (name, is_image, rect, order) in enumerate(printed):
        for other, other_is_image, other_rect, _ in printed[index + 1 :]:
            if not (is_image and other_is_image) and _overlap(rect, other_rect):
                yield f"{name} lies over {other}"
        for shape in shapes:
            if _overlap(rect, shape[2]) and not _is_behind(shape, order):
                yield from _over_shape(name, is_image, rect, order, shape)


def _is_behind(shape, order):
    """Return whether a shape is a pattern of its design, painted before what stands on it."""
    name, _, _, painted = shape
    return painted < order and any(mark in name for mark in BACKGROUNDS)


def _over_shape(name, is_image, rect, order, shape):
    """Yield what is wrong with a text or a QR code that a shape reaches into."""
    other, kind, place, painted = shape
    if kind in ("rule", "line") and not is_image:
        yield f"{name} crosses {other}"
    if kind == "panel" and not _inside(rect, place):
        yield f"{name} crosses the border of {other}"
    if painted > order and (is_image or kind not in ("rule", "line")):
        yield f"{other} is painted over {name}"


def _whole(tmp_path, inputs):
    """Print a document: nothing is cut off, and its fallback text reads back as it was given."""
    result, layout = _printed(tmp_path, inputs)
    assert _faults(layout) == []
    if inputs.doc_type in TYPED_KINDS:
        validate_fallback_text_in_pdf(
            document_label=inputs.doc_type,
            reader=PdfReader(inputs.output_path),
            fallback_sections=inputs.fallback_sections,
            fallback_summary=result.fallback_summary,
        )


def _is_what_was_planned(inputs, result):
    """The finished PDF shows its inputs, and planning alone tells what is in it."""
    validate_rendered_pdf_document(
        inputs=inputs,
        result=result,
        document_label=f"{inputs.design_name} {inputs.doc_type} {inputs.page_size.name}",
    )
    assert plan_document_summary(inputs) == result.document_summary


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


def _faults(layout):
    return [
        f"page {page['page_num']}: {fault}"
        for page in layout["pages"]
        for fault in _page_faults(page)
    ]


@pytest.mark.parametrize("design,kind,size", every_document(kinds=LONG, papers=PAPERS))
def test_long_values_are_printed_whole(tmp_path, design, kind, size):
    inputs = _long_values(tmp_path, design, kind, size)
    _whole(tmp_path, inputs)

    if kind == "main":
        first, *_ = PdfReader(inputs.output_path).pages
        text = " ".join(first.extract_text().lower().split())
        assert "update 127" in text
        assert f"original backup id: {'ab' * 8}" in text
        assert "you need no earlier update" in text


def _assert_page_elements(inputs, layout, design, kind, size, codes=None):
    """Check page roles and the position of each planned element on the same print."""
    printed = parts_of_pages(layout)
    words = words_of(inputs, design, size)

    roles = []
    for number, parts in enumerate(printed, start=1):
        page = plan_page_elements(
            design, size, kind, words, page_number=number, page_count=len(printed), codes=codes
        )
        roles.append(page.role)

        assert_printed_elements(page, parts)
    assert roles[0] == "first" and set(roles[1:]) <= {"later", "trailing"}
    if codes is not None:
        assert roles[1] == "later"
    assert (roles[-1] == "trailing") == (kind == "kit")


@pytest.mark.parametrize("design,kind,size", every_document(papers=PAPERS))
def test_sample_is_printed_whole(printed_sample, design, kind, size, subtests):
    """Make every check that holds for any document on one print of each."""
    sample = printed_sample(design, kind, size)

    layout = sample.layout()
    if kind in ("recovery", "kit_index") and size in (A4, A5):
        with subtests.test("page elements and roles"):
            _assert_page_elements(sample.inputs, layout, design, kind, size)
    assert _faults(layout) == []
    _is_what_was_planned(sample.inputs, sample.result)
    _brings_its_fonts(sample.path)


def _corners(squares):
    """Return where QR codes start and how wide they are, in one order."""
    return sorted((square["x_mm"], square["y_mm"], square["width_mm"]) for square in squares)


@pytest.mark.parametrize("codes", CODES)
@pytest.mark.parametrize("design,kind,size", every_document(kinds=("main", "kit"), papers=PAPERS))
def test_pages_of_codes_are_printed_whole(tmp_path, design, kind, size, codes, subtests):
    pages = plan_qr_pages(design, size, kind)
    page = pages.first.capacity
    count = {"one": 1, "a-page-and-one": page + 1, "120": 120}[codes]
    if codes == "a-page-and-one":
        assert pages.split(count) == (page, 1)

    inputs = with_codes(sample_document(tmp_path / "document.pdf", design, kind, size), count)
    result, layout = _printed(tmp_path, inputs)

    if codes == "a-page-and-one" and size in (A4, A5):
        with subtests.test("page elements and roles"):
            _assert_page_elements(inputs, layout, design, kind, size, count)

    codes_of = [
        [part["rect"] for part in sheet["components"] if part["component_type"] == "image"]
        for sheet in layout["pages"]
    ]
    held = [len(printed) for printed in codes_of]
    assert sum(held) == count
    assert pages.page_count(count) == len(held)
    assert held == [*pages.split(count), *[0] * pages.trailing]
    for number, (sheet, printed) in enumerate(zip(layout["pages"], codes_of, strict=True), 1):
        assert all(_inside(rect, sheet["rect"], 0) for rect in printed)
        assert not any(_overlap(first, second) for first, second in combinations(printed, 2))
        assert _corners(printed) == [
            pytest.approx(corner) for corner in _corners(map(asdict, pages.squares(number, count)))
        ]
    assert _faults(layout) == []
    if codes == "one":
        _is_what_was_planned(inputs, result)


@pytest.mark.parametrize("rows", tuple(FREE_TEXT))
@pytest.mark.parametrize("design,kind,size", every_document(kinds=("kit_index",), papers=PAPERS))
def test_free_text_is_printed_whole_or_refused_by_name(tmp_path, design, kind, size, rows):
    made = sample_document(tmp_path / "document.pdf", design, kind, size)
    inputs = replace(made, context={**made.context, "inventory_rows": FREE_TEXT[rows]})
    if rows in ONE_LINE_NAMES and size != A5:
        with pytest.raises(ValueError, match=r"p1-inventory-0-inventory-(component|status)-0"):
            _layout(tmp_path, inputs)
        return

    assert _faults(_layout(tmp_path, inputs)) == []


def test_faults_are_found_in_a_layout_report():
    def part(name, kind, box, used=None):
        made = {"component_id": name, "component_type": kind, "rect": _rect(*box)}
        return made | ({"used_rect": _rect(*used)} if used else {})

    page = {
        "page_num": 1,
        "rect": _rect(0, 0, 100, 100),
        "overflow_component_ids": ["p1-title"],
        "out_of_bounds_component_ids": ["p1-stamp"],
        "separation_constraints": [
            {"first_region_id": "p1-a", "second_region_id": "p1-b", "satisfied": False}
        ],
        "components": [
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
        ],
    }

    assert _faults({"pages": [page]}) == [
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


def _rect(x, y, width, height):
    return {"x_mm": x, "y_mm": y, "right_mm": x + width, "bottom_mm": y + height}
