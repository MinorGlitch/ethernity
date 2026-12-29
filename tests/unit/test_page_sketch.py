"""What a drawn page says, compared with the page that is really printed."""

from __future__ import annotations

import ast
import json
import re
import shutil
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, replace
from functools import cache
from itertools import product
from pathlib import Path
from statistics import median

import pytest
from textual.color import Color

from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.backend_dispatch import plan_page_elements
from ethernity.render.copy_catalog import build_copy_bundle
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf.components import (
    EllipsePlan,
    ImageBoxPlan,
    PanelPlan,
    RulePlan,
    TextBoxPlan,
)
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from ethernity.render.direct_pdf.types import PdfColor, PdfRect
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.template import GridLayout, LayoutElement
from ethernity.render.types import DocumentOrigin, RenderInputs, ShardPosition
from ethernity.tasks.models import DocumentKind
from ethernity.tasks.page_sketch import Mark, PageSketch, PrintedDocument, page_sketch
from ethernity.tasks.task_types import TaskKey
from tests.support.documents import inputs_for
from tests.support.samples import PAPER_NAMES, SHARD_KINDS, every_document

PICTURES = Path(__file__).parents[2] / "src" / "ethernity" / "app" / "desk" / "pictures.py"

SHEET = ShardPosition(index=1, total=3, threshold=2)
# Each document as tests.support.documents prints it, and the name it has in the design files.
DOCUMENTS: dict[str, PrintedDocument] = {
    "main": PrintedDocument("backup"),
    "recovery": PrintedDocument("guide"),
    "kit_index": PrintedDocument("inventory"),
    "shard": PrintedDocument("sheet", sheet=SHEET),
    "signing_key_shard": PrintedDocument("signing_sheet", sheet=SHEET),
    "kit": PrintedDocument("kit"),
}
DESIGNS = list_design_definitions()
EVERY_DOCUMENT = every_document(papers=PAPER_NAMES)
# The documents whose pages are filled with codes, however many pages that takes.
FULL_OF_CODES = ("main", "kit")
# What the engine names the parts of a line of the text to type, and its words.
PART_OF_A_LINE = re.compile(r"p\d+-fallback-")
WORDS_OF_A_LINE = re.compile(r"p\d+-fallback-[\d-]+-words$")
# Pages are only planned here, so nothing is ever written to this folder.
NOT_WRITTEN = Path("not-written")
# How far a mark may reach over the edge of the page, as a part of the page.
OVERHANG = 0.02


def _grids(elements: Iterable[LayoutElement]) -> Iterator[GridLayout]:
    """The grids of cards for the codes, in whatever stack they are."""
    for element in elements:
        if element.stack is not None:
            if element.stack.grid is not None:
                yield element.stack.grid
            yield from _grids(element.stack.children)


def _has_field(design: str, paper: str) -> bool:
    """Tell whether the design prints a ruled field behind its codes."""
    template = load_page_template(DESIGNS[design].directory, PAPER_SIZES[paper])
    grids = _grids(template.document("main").first.elements)
    return any(grid.background is not None for grid in grids)


def _inputs(tmp_path: Path, design: str, paper: str, name: str) -> RenderInputs:
    """What the engine gets for this document. The samples have the origin of a new backup."""
    inputs = inputs_for(tmp_path, design, name, size=PAPER_SIZES[paper])
    return replace(inputs, origin=DocumentOrigin(kind="recovery_kit")) if name == "kit" else inputs


@cache
def _printed_guide(
    design: str,
    paper: str,
    *,
    passphrase: str | None = None,
    sheets: int | None = 3,
) -> tuple[tuple[object, ...], ...]:
    """The pages of a guide of three or more, of a backup with sheets unless told otherwise."""
    inputs = inputs_for(
        NOT_WRITTEN, design, "recovery", size=PAPER_SIZES[paper], payload_size=12_000
    )
    details = build_recovery_meta(
        passphrase=passphrase,
        quorum_threshold=2 if sheets else None,
        quorum_shares=sheets,
        signing_pub=b"\x31" * 32,
    )
    return _printed_pages(replace(inputs, recovery_meta=details))


def _printed_pages(inputs: RenderInputs) -> tuple[tuple[object, ...], ...]:
    """Everything that the PDF engine puts on each page."""
    surface = build_document_surface(inputs)
    try:
        plan = plan_document(surface, inputs)
    finally:
        surface.close()
    return tuple(tuple(page.plans) for page in plan.page_plans)


def _printed(inputs: RenderInputs, page_number: int = 1) -> tuple[object, ...]:
    return _printed_pages(inputs)[page_number - 1]


@cache
def _printed_when_full(design: str, paper: str, name: str, page_number: int) -> tuple[object, ...]:
    """What is on a page of a document that has codes in all places up to there."""
    pages = (page_sketch(design, paper, DOCUMENTS[name], n) for n in range(1, page_number + 1))
    inputs = _inputs(NOT_WRITTEN, design, paper, name)
    return _printed(_with_codes(inputs, sum(len(page.codes) for page in pages)), page_number)


@cache
def _sample_page(design: str, paper: str, name: str) -> tuple[PageSketch, tuple[object, ...]]:
    """Page 1 of the sample of a document, as it is drawn and as it is printed."""
    printed = _printed(_inputs(NOT_WRITTEN, design, paper, name))
    return page_sketch(design, paper, DOCUMENTS[name]), printed


def _full_page(
    design: str, paper: str, name: str, page_number: int
) -> tuple[PageSketch, tuple[object, ...]]:
    """A page that has codes in all places, as it is drawn and as it is printed."""
    sketch = page_sketch(design, paper, DOCUMENTS[name], page_number)
    return sketch, _printed_when_full(design, paper, name, page_number)


def _text_boxes(page: tuple[object, ...]) -> list[tuple[str, TextBoxPlan]]:
    return [
        (" ".join(line.text for line in plan.lines), plan)
        for plan in page
        if isinstance(plan, TextBoxPlan)
    ]


def _texts(page: tuple[object, ...]) -> list[str]:
    return [text for text, _ in _text_boxes(page)]


def _printed_title(page: tuple[object, ...], title: str) -> TextBoxPlan:
    return min(
        (plan for text, plan in _text_boxes(page) if text == title),
        key=lambda plan: plan.rect.y_mm,
    )


def _printed_bands(page: tuple[object, ...], paper: str) -> list[PanelPlan]:
    size = PAPER_SIZES[paper]
    return [
        plan
        for plan in page
        if isinstance(plan, PanelPlan)
        and plan.fill is not None
        and plan.rect.y_mm < 0.1
        and plan.rect.width_mm > 0.99 * size.width_mm
        and plan.rect.height_mm < size.height_mm / 5
    ]


def _printed_second_ink(inputs: RenderInputs, page: tuple[object, ...]) -> str | None:
    """The ink of the second line. None when this design does not print it."""
    words = build_copy_bundle(
        doc_type=inputs.doc_type, context={"origin": asdict(inputs.origin)}, shard=inputs.shard
    )["subtitle"]
    found = [plan for text, plan in _text_boxes(page) if text.upper() == str(words).upper()]
    highest = min(found, key=lambda plan: plan.rect.y_mm, default=None)
    return _hex(highest.fit.style.color) if highest else None


def _printed_rule(page: tuple[object, ...], title: TextBoxPlan, paper: str) -> str | None:
    """The colour of the first line across the top part of the page, below the title."""
    size = PAPER_SIZES[paper]
    rules = [
        plan
        for plan in page
        if isinstance(plan, RulePlan)
        and plan.rect.width_mm >= 0.6 * size.width_mm
        and title.rect.y_mm < plan.rect.y_mm < 0.3 * size.height_mm
    ]
    highest = min(rules, key=lambda plan: plan.rect.y_mm, default=None)
    return _hex(highest.color) if highest else None


def _hex(colour: PdfColor | None) -> str | None:
    return None if colour is None else f"#{colour.red:02x}{colour.green:02x}{colour.blue:02x}"


def _place(rect: PdfRect, paper: str) -> tuple[float, float, float, float]:
    size = PAPER_SIZES[paper]
    return (
        rect.x_mm / size.width_mm,
        rect.y_mm / size.height_mm,
        rect.width_mm / size.width_mm,
        rect.height_mm / size.height_mm,
    )


def _code_places(page: tuple[object, ...], paper: str) -> list[tuple[float, ...]]:
    return [_place(plan.rect, paper) for plan in page if isinstance(plan, ImageBoxPlan)]


# A painted box smaller than this part of the page in both directions is seen in no drawing.
TOO_SMALL = 0.003


def _printed_paint(page: tuple[object, ...], paper: str) -> list[tuple[object, ...]]:
    """The painted boxes and the lines around them, but for the paper itself and for dots."""
    paint: list[tuple[object, ...]] = []
    for plan in page:
        if isinstance(plan, RulePlan):
            paint.append(("fill", _hex(plan.color), *_place(plan.rect, paper)))
        elif isinstance(plan, (PanelPlan, EllipsePlan)):
            place = _place(plan.rect, paper)
            if min(place[2:]) > 0.99:
                continue
            for kind, colour in (("fill", plan.fill), ("frame", plan.stroke)):
                if colour is not None:
                    paint.append((kind, _hex(colour), *place))
    return [box for box in paint if box[0] != "fill" or max(box[4:]) >= TOO_SMALL]


def _painted_field(page: tuple[object, ...]) -> tuple[object, ...]:
    """The ruled field that some designs print behind the codes. The engine names its parts."""
    return tuple(
        plan
        for plan in page
        if isinstance(plan, (PanelPlan, RulePlan)) and "-grid-" in plan.component_id
    )


def _is_same_paint(one: tuple[object, ...], other: tuple[object, ...]) -> bool:
    return one[:2] == other[:2] and one[2:] == pytest.approx(other[2:], abs=1e-6)


def _paint(sketch: PageSketch) -> list[tuple[object, ...]]:
    return [
        (mark.kind, mark.colour, mark.x, mark.y, mark.width, mark.height)
        for mark in sketch.marks
        if mark.kind != "words"
    ]


def _words(sketch: PageSketch) -> list[Mark]:
    return [mark for mark in sketch.marks if mark.kind == "words"]


def _lines_to_type(page: tuple[object, ...]) -> list[list[PdfRect]]:
    """The lines of the text to type, column by column: their words, below the numbers."""
    columns: dict[float, list[PdfRect]] = {}
    for plan in page:
        if isinstance(plan, TextBoxPlan) and WORDS_OF_A_LINE.match(plan.component_id):
            columns.setdefault(round(plan.rect.x_mm, 3), []).append(plan.rect)
    return [columns[left] for left in sorted(columns)]


def _inks_of_the_lines(page: tuple[object, ...]) -> set[str | None]:
    """The colours that the words of the lines to type are printed in."""
    return {
        _hex(plan.fit.style.color)
        for plan in page
        if isinstance(plan, TextBoxPlan) and WORDS_OF_A_LINE.match(plan.component_id)
    }


def _places(sketch: PageSketch) -> list[tuple[float, ...]]:
    return [(code.x, code.y, code.width, code.height) for code in sketch.codes]


def _with_codes(inputs: RenderInputs, count: int) -> RenderInputs:
    frames = tuple(replace(inputs.frames[0], index=i, total=count) for i in range(count))
    return replace(inputs, frames=frames, qr_payloads=tuple(f"code {i}" for i in range(count)))


@pytest.mark.parametrize("design,name,paper", EVERY_DOCUMENT)
def test_a_drawn_page_has_what_is_printed_on_it(
    subtests: pytest.Subtests, design: str, paper: str, name: str
) -> None:
    inputs = _inputs(NOT_WRITTEN, design, paper, name)

    # Each check asks for its pages itself, so a page that can't be made hides no other check.
    with subtests.test("title, inks and lines of the sample"):
        _check_title_inks_and_lines(*_sample_page(design, paper, name), inputs, paper)
    if name in SHARD_KINDS:
        with subtests.test("code of the sample"):
            _check_code_of_a_shard(*_sample_page(design, paper, name), paper)
    elif name not in FULL_OF_CODES:
        with subtests.test("codes of the sample"):
            _check_codes(*_sample_page(design, paper, name), paper)
    else:
        # The sample has one code. These pages have codes in all their places.
        for number in (1, 2):
            with subtests.test(f"codes of full page {number}"):
                assert page_sketch(design, paper, DOCUMENTS[name], number).codes
                _check_codes(*_full_page(design, paper, name, number), paper)
            with subtests.test(f"title and second ink of full page {number}"):
                sketch, full = _full_page(design, paper, name, number)
                assert sketch.title in _texts(full)
                assert sketch.subtitle_ink == _printed_second_ink(inputs, full)
            with subtests.test(f"paint of full page {number}"):
                _check_paint(*_full_page(design, paper, name, number), paper)
            with subtests.test(f"texts of full page {number}"):
                _check_texts(*_full_page(design, paper, name, number), paper)
        with subtests.test("field behind the codes of full page 1"):
            _check_field(design, paper, name)


def _check_title_inks_and_lines(
    sketch: PageSketch, page: tuple[object, ...], inputs: RenderInputs, paper: str
) -> None:
    size = PAPER_SIZES[paper]
    panels = [plan for plan in page if isinstance(plan, PanelPlan) and plan.fill is not None]
    papers = [_hex(plan.fill) for plan in panels if plan.rect.height_mm > 0.99 * size.height_mm]
    bands = [_hex(plan.fill) for plan in _printed_bands(page, paper)]

    assert (sketch.width_mm, sketch.height_mm) == (size.width_mm, size.height_mm)
    assert [sketch.paper] == (papers or ["#ffffff"])
    assert sketch.title in _texts(page)
    title = _printed_title(page, sketch.title)
    assert sketch.ink == _hex(title.fit.style.color)
    assert sketch.title_at == pytest.approx(_place(title.rect, paper)[:2])
    assert sketch.subtitle_ink == _printed_second_ink(inputs, page)
    # The title is drawn by itself, and nobody could tell the words on the band from the band.
    below_band = max(
        (_place(plan.rect, paper)[3] for plan in _printed_bands(page, paper)), default=0
    )
    assert all((mark.x, mark.y) != sketch.title_at for mark in _words(sketch))
    assert all(mark.y >= below_band for mark in _words(sketch))
    assert sketch.rule == _printed_rule(page, title, paper)
    assert [sketch.band.fill if sketch.band else None] == (bands or [None])


def _check_paint(sketch: PageSketch, page: tuple[object, ...], paper: str) -> None:
    field = _painted_field(page)
    printed = _printed_paint(tuple(plan for plan in page if plan not in field), paper)
    around_field = _printed_paint(field, paper)
    drawn = [
        box
        for box in _paint(sketch)
        if not any(_is_same_paint(box, other) for other in around_field)
    ]

    assert printed
    assert len(drawn) == len(printed)
    for box in printed:
        assert any(_is_same_paint(mark, box) for mark in drawn), box


def _check_field(design: str, paper: str, name: str) -> None:
    """The codes are drawn larger than printed, so a field ruled for them would not fit them."""
    field = _printed_paint(_painted_field(_printed_when_full(design, paper, name, 1)), paper)
    drawn = _paint(page_sketch(design, paper, DOCUMENTS[name]))

    if _has_field(design, paper):
        assert field
        assert not [box for box in field if any(_is_same_paint(mark, box) for mark in drawn)]
    else:
        assert not field


def _check_texts(sketch: PageSketch, page: tuple[object, ...], paper: str) -> None:
    """Every printed text is a mark, but for the title and the words on the band."""
    title = _printed_title(page, sketch.title)
    below_band = max((plan.rect.bottom_mm for plan in _printed_bands(page, paper)), default=0)
    others = [plan for _, plan in _text_boxes(page) if plan is not title]
    on_band = [p for p in others if p.rect.y_mm + p.rect.height_mm / 2 < below_band]

    printed = sorted(
        (_hex(plan.fit.style.color) or "", _place(plan.rect, paper)[1])
        for plan in others
        if plan not in on_band
    )
    words = sorted((mark.colour, mark.y) for mark in _words(sketch))

    assert bool(on_band) == (sketch.band is not None)
    assert [colour for colour, _ in words] == [colour for colour, _ in printed]
    # A line below one that needs more room than its box moves down a little when it is printed.
    assert [y for _, y in words] == pytest.approx([y for _, y in printed], abs=0.005)


def _check_codes(sketch: PageSketch, page: tuple[object, ...], paper: str) -> None:
    assert _places(sketch) == pytest.approx(_code_places(page, paper), abs=1e-6)


def _check_code_of_a_shard(sketch: PageSketch, page: tuple[object, ...], paper: str) -> None:
    """Some designs print the code of a shard higher above more lines of text."""
    ((x, y, width, height),) = _places(sketch)
    ((printed_x, printed_y, printed_width, printed_height),) = _code_places(page, paper)
    assert (x, width, height) == pytest.approx((printed_x, printed_width, printed_height))
    assert -1e-6 <= y - printed_y < 0.02


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_every_mark_can_be_drawn_on_the_first_a_middle_and_the_last_page(
    subtests: pytest.Subtests, design: str, paper: str
) -> None:
    documents = {name: DOCUMENTS[name] for name in DOCUMENTS if name in DESIGNS[design].documents}
    documents["update"] = PrintedDocument("backup", "add_files")
    documents["rebuilt"] = PrintedDocument("backup", "rebuild")

    for name, document in documents.items():
        for number in (1, 3, 6):
            with subtests.test(f"{name}, page {number} of 6"):
                _check_marks(page_sketch(design, paper, document, number, 6))
    with subtests.test("instructions at the end of a kit"):
        _check_last_page_of_a_kit(design, paper)


def _check_marks(page: PageSketch) -> None:
    assert page.marks
    assert all(0 <= place < 1 for place in page.title_at)
    for mark in page.marks:
        assert mark.kind in ("fill", "frame", "words")
        assert Color.parse(mark.colour).a == 1
        assert mark.width > 0 and mark.height > 0
        assert mark.x >= -OVERHANG and mark.x + mark.width <= 1 + OVERHANG
        assert mark.y >= -OVERHANG and mark.y + mark.height <= 1 + OVERHANG
        assert (mark.line > 0) == (mark.kind == "words")


def _check_last_page_of_a_kit(design: str, paper: str) -> None:
    kit = PrintedDocument("kit", "kit")
    before, last = (page_sketch(design, paper, kit, number, 6) for number in (5, 6))

    assert before.body == "codes" and before.codes
    assert last.body == "instructions" and not last.codes
    assert last.title == "RECOVERY KIT"
    assert (last.paper, last.ink) == (before.paper, before.ink)


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_the_text_of_a_guide_stands_about_where_it_is_printed(
    subtests: pytest.Subtests, design: str, paper: str
) -> None:
    for number in (1, 2):
        with subtests.test(f"columns of page {number}"):
            _check_columns(design, paper, number)

    # The text stands below the details, and a guide has more or fewer of them. Its first line
    # stands below the name of its part of the text.
    usual, update = PrintedDocument("guide"), PrintedDocument("guide", "add_files")
    with subtests.test("start in a usual guide"):
        assert 0 < _start_below_the_sketch(design, paper, usual) < 9
    with subtests.test("start in the guide of an update"):
        assert 0 < _start_below_the_sketch(design, paper, update, sheets=None) < 9
    with subtests.test("start in a guide with a passphrase"):
        words = " ".join(["velvet"] * 24)
        below = _start_below_the_sketch(design, paper, usual, sheets=None, passphrase=words)
        assert 0 < below < 18


def _start_below_the_sketch(
    design: str, paper: str, document: PrintedDocument, **details: object
) -> float:
    """How far below the start in the sketch the first line is printed, in millimetres."""
    printed = _lines_to_type(_printed_guide(design, paper, **details)[0])[0][0].y_mm
    return printed - page_sketch(design, paper, document).marks[-1].y * PAPER_SIZES[paper].height_mm


def _check_columns(design: str, paper: str, number: int) -> None:
    """There are words in every column of the text, from its first line to its last."""
    size = PAPER_SIZES[paper]
    plans = _printed_guide(design, paper)[number - 1]
    printed = _lines_to_type(plans)

    page = page_sketch(design, paper, DOCUMENTS["recovery"], number)
    columns = page.marks[-len(printed) :]

    assert {column.colour for column in columns} == _inks_of_the_lines(plans)
    for column, lines in zip(columns, printed, strict=True):
        line = median(b.y_mm - a.y_mm for a, b in zip(lines, lines[1:], strict=False))
        left, right = column.x * size.width_mm, (column.x + column.width) * size.width_mm
        top, bottom = column.y * size.height_mm, (column.y + column.height) * size.height_mm
        assert column.kind == "words"
        assert column.line * size.height_mm == pytest.approx(line, abs=0.01)
        # The numbers of the lines are in the column too. A name can be above the first line.
        assert left <= lines[0].x_mm < lines[0].right_mm == pytest.approx(right, abs=0.01)
        assert top <= lines[0].y_mm < top + 2.5 * line
        assert bottom - 2.5 * line < lines[-1].bottom_mm <= bottom
    for left, right in zip(columns, columns[1:], strict=False):
        assert left.x + left.width <= right.x
        assert (left.y, left.width, left.height) == (right.y, right.width, right.height)


def test_a_design_with_two_columns_of_text_is_checked_above() -> None:
    guides = [_printed_guide(design, "A4")[0] for design in DESIGNS]

    assert {len(_lines_to_type(guide)) for guide in guides} == {1, 2}


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_a_shard_has_its_text_to_type_and_what_is_drawn_around_it(
    tmp_path: Path, subtests: pytest.Subtests, design: str, paper: str
) -> None:
    for name in SHARD_KINDS:
        with subtests.test(name):
            _check_page_of_a_shard(tmp_path, design, paper, name)


def _check_page_of_a_shard(tmp_path: Path, design: str, paper: str, name: str) -> None:
    size = PAPER_SIZES[paper]
    # A usual shard. A longer text can be printed in smaller letters.
    inputs = inputs_for(tmp_path, design, name, size=size, payload_size=200)
    printed = _printed(inputs)
    around = tuple(
        plan
        for plan in printed
        if isinstance(plan, (PanelPlan, RulePlan, EllipsePlan))
        and not PART_OF_A_LINE.match(plan.component_id)
    )
    ((first, *others),) = _lines_to_type(printed)

    page = page_sketch(design, paper, DOCUMENTS[name])
    text = page.marks[-1]

    line = median(b.y_mm - a.y_mm for a, b in zip([first, *others], others, strict=False))
    assert text.kind == "words"
    assert {text.colour} == _inks_of_the_lines(printed)
    assert text.line * size.height_mm == pytest.approx(line, abs=0.01)
    assert (text.x + text.width) * size.width_mm == pytest.approx(first.right_mm, abs=0.01)
    # Eight lines and the name above them.
    assert 8.5 * text.line < text.height < 10 * text.line
    assert {paint[:2] for paint in _printed_paint(around, paper)} == {
        paint[:2] for paint in _paint(page)
    }
    band = max((plan.rect.bottom_mm for plan in _printed_bands(printed, paper)), default=0)
    inks = {
        _hex(plan.fit.style.color)
        for _, plan in _text_boxes(printed)
        if plan.rect.y_mm >= band and not PART_OF_A_LINE.match(plan.component_id)
    }
    assert inks <= {mark.colour for mark in _words(page)} | {page.ink}


def test_an_inventory_has_the_words_of_its_rows(subtests: pytest.Subtests) -> None:
    designs = [name for name, design in DESIGNS.items() if design.supports_doc_type("kit_index")]

    assert designs
    for design, paper in product(designs, PAPER_NAMES):
        with subtests.test(f"{design} on {paper}"):
            _check_rows_of_an_inventory(design, paper)


def _check_rows_of_an_inventory(design: str, paper: str) -> None:
    size = PAPER_SIZES[paper]
    # A usual backup has six documents to list.
    rows = plan_page_elements(design, size, "kit_index", rows=6).rows
    printed = [row.rect.y_mm / size.height_mm for row in rows if row.kind == "text"]

    drawn = [mark.y for mark in _words(page_sketch(design, paper, DOCUMENTS["kit_index"]))]

    assert len(printed) >= 6
    assert all(any(abs(y - mark) < 0.002 for mark in drawn) for y in printed)


def test_a_page_that_is_not_full_has_only_the_codes_that_are_left(
    subtests: pytest.Subtests,
) -> None:
    for design in DESIGNS:
        with subtests.test(design):
            _check_codes_that_are_left(design)


def _check_codes_that_are_left(design: str) -> None:
    document = PrintedDocument("backup")
    first = len(page_sketch(design, "A4", document).codes)
    later = page_sketch(design, "A4", document, 2).codes

    document = PrintedDocument("backup", codes=first + len(later) + 2)

    assert len(page_sketch(design, "A4", document, 1).codes) == first
    assert page_sketch(design, "A4", document, 2).codes == later
    left = page_sketch(design, "A4", document, 3).codes
    # Some designs spread the codes of a row that is not full, and some put them in the middle.
    assert len(left) == 2
    assert {(code.y, code.width, code.height) for code in left} == {
        (code.y, code.width, code.height) for code in later[:2]
    }


def test_each_design_has_its_own_colours(subtests: pytest.Subtests) -> None:
    # The paper, the ink, the second ink, the rule and the band.
    colours = {
        "archive": ("#ffffff", "#111418", "#111418", "#0f172a", None),
        "forge": ("#ffffff", "#0f172a", "#475569", "#0f172a", None),
        "ledger": ("#fbf6ef", "#0b1a26", "#2f4352", "#2b3f46", None),
        "maritime": ("#f2f6f7", "#0c2230", None, "#1f5e73", None),
        "sentinel": ("#ffffff", "#000000", "#9c7f49", "#000000", "#f2a20d"),
    }

    for design, expected in colours.items():
        with subtests.test(design):
            sketch = page_sketch(design, "A4", PrintedDocument("backup"))
            band = sketch.band.fill if sketch.band else None
            found = (sketch.paper, sketch.ink, sketch.subtitle_ink, sketch.rule, band)
            assert found == expected
    assert set(colours) == set(DESIGNS)


def test_a_document_has_the_title_of_the_task_that_prints_it(subtests: pytest.Subtests) -> None:
    titles: tuple[tuple[DocumentKind, TaskKey, str], ...] = (
        ("backup", "backup", "MAIN DOCUMENT"),
        ("backup", "add_files", "UPDATE DOCUMENT"),
        ("backup", "rebuild", "REBUILT BACKUP MAIN DOCUMENT"),
        ("guide", "backup", "RECOVERY DOCUMENT"),
        ("guide", "add_files", "RECOVERY DOCUMENT"),
        ("guide", "rebuild", "RECOVERY DOCUMENT"),
        ("inventory", "backup", "RECOVERY KIT INDEX"),
        ("inventory", "rebuild", "REBUILT BACKUP RECOVERY KIT INDEX"),
        ("sheet", "backup", "SHARD DOCUMENT"),
        ("sheet", "add_files", "REPLACEMENT SHARD DOCUMENT"),
        ("sheet", "rebuild", "REBUILT BACKUP SHARD DOCUMENT"),
        ("sheet", "replace_recovery_docs", "REPLACEMENT SHARD DOCUMENT"),
        ("signing_sheet", "backup", "SIGNING KEY SHARD"),
        ("signing_sheet", "add_files", "REPLACEMENT SIGNING KEY SHARD"),
        ("signing_sheet", "rebuild", "REBUILT BACKUP SIGNING KEY SHARD"),
        ("signing_sheet", "replace_recovery_docs", "REPLACEMENT SIGNING KEY SHARD"),
        ("kit", "kit", "RECOVERY KIT"),
    )

    for document, task, title in titles:
        with subtests.test(f"{document} of {task}"):
            sheet = SHEET if document in ("sheet", "signing_sheet") else None
            sketch = page_sketch("sentinel", "A4", PrintedDocument(document, task, sheet=sheet))
            assert sketch.title == title


def test_a_kit_never_comes_from_a_backup() -> None:
    assert PrintedDocument("kit").origin == DocumentOrigin(kind="recovery_kit")
    assert PrintedDocument("kit", "kit").origin == DocumentOrigin(kind="recovery_kit")


def test_a_page_says_what_it_is_filled_with(subtests: pytest.Subtests) -> None:
    bodies = {
        "main": "codes",
        "recovery": "text",
        "kit_index": "table",
        "shard": "sheet",
        "signing_key_shard": "sheet",
        "kit": "codes",
    }

    for name, body in bodies.items():
        with subtests.test(name):
            sketch = page_sketch("sentinel", "A4", DOCUMENTS[name])
            assert sketch.body == body
            assert bool(sketch.codes) == (body in ("codes", "sheet"))


def test_a_design_without_a_line_below_the_title_gets_none() -> None:
    sheet = PrintedDocument("sheet", sheet=SHEET)

    assert page_sketch("ledger", "A4", sheet).rule is None
    assert page_sketch("sentinel", "A4", sheet).rule == "#000000"


def test_a_design_prints_its_second_line_only_where_it_wants_to() -> None:
    update = PrintedDocument("backup", "add_files", update_number=3, backup_id="8d44f129")

    assert page_sketch("maritime", "A4", PrintedDocument("backup")).subtitle_ink is None
    assert page_sketch("maritime", "A4", update).subtitle_ink == "#0c2230"


def test_an_update_has_no_second_line_until_its_number_and_backup_are_known(
    subtests: pytest.Subtests,
) -> None:
    updates = {
        "nothing known": PrintedDocument("backup", "add_files"),
        "number known": PrintedDocument("backup", "add_files", update_number=3),
        "backup known": PrintedDocument("backup", "add_files", backup_id="8d44f129"),
    }

    for known, update in updates.items():
        with subtests.test(known):
            sketch = page_sketch("sentinel", "A4", update)
            assert (sketch.title, sketch.subtitle_ink) == ("UPDATE DOCUMENT", None)


def test_a_shard_and_nothing_else_has_a_place_among_the_shards(subtests: pytest.Subtests) -> None:
    refused: tuple[tuple[DocumentKind, ShardPosition | None], ...] = (
        ("sheet", None),
        ("signing_sheet", None),
        ("backup", SHEET),
    )

    for document, place in refused:
        with subtests.test(document), pytest.raises(ValueError, match="sheet"):
            PrintedDocument(document, sheet=place)


def test_a_page_count_that_nobody_knows_stays_unknown() -> None:
    document = PrintedDocument("guide")

    unknown = page_sketch("sentinel", "A4", document)
    known = page_sketch("sentinel", "A4", document, 21, 54)

    assert (unknown.page_number, unknown.page_count) == (1, None)
    assert (known.page_number, known.page_count) == (21, 54)


def test_a_page_that_does_not_exist_is_refused(subtests: pytest.Subtests) -> None:
    for number, count in ((0, None), (0, 3), (4, 3)):
        with subtests.test(f"page {number} of {count}"), pytest.raises(ValueError, match="page"):
            page_sketch("sentinel", "A4", PrintedDocument("backup"), number, count)


def test_a_paper_size_that_does_not_exist_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown paper size"):
        page_sketch("sentinel", "A0", PrintedDocument("backup"))


def _is_plain(sketch: PageSketch, title: str) -> bool:
    colours = (sketch.paper, sketch.ink, sketch.subtitle_ink, sketch.band, sketch.rule)
    has_nothing_on_it = not any(colours) and not sketch.codes and not sketch.marks
    return sketch.title == title and has_nothing_on_it and sketch.title_at == (0.07, 0.05)


def test_an_unknown_design_gives_a_plain_page_with_the_name_of_the_document() -> None:
    sketch = page_sketch("nobody-has-this", "A5", PrintedDocument("backup", "rebuild"), 2, 9)

    assert _is_plain(sketch, "REBUILT BACKUP MAIN DOCUMENT")
    assert (sketch.width_mm, sketch.height_mm) == (148, 210)
    assert (sketch.page_number, sketch.page_count) == (2, 9)


def test_a_document_that_a_design_never_prints_is_plain(subtests: pytest.Subtests) -> None:
    without = [name for name, design in DESIGNS.items() if "kit_index" not in design.documents]

    assert without
    for design, paper in product(without, PAPER_NAMES):
        with subtests.test(f"{design} on {paper}"):
            sketch = page_sketch(design, paper, PrintedDocument("inventory"))
            assert _is_plain(sketch, "RECOVERY KIT INDEX")


@pytest.fixture
def own_design(tmp_path: Path) -> Callable[[str, Callable[[dict], None]], str]:
    """Make a changed copy of a design under another name."""

    def make(original: str, change: Callable[[dict], None]) -> str:
        folder = tmp_path / "own"
        shutil.copytree(DESIGNS[original].directory, folder)
        for name in ("design.json", "style.json"):
            path = folder / name
            data = json.loads(path.read_text(encoding="utf-8"))
            data["name"] = "own"
            change(data)
            path.write_text(json.dumps(data), encoding="utf-8")
        return str(folder)

    return make


def _document(data: dict, name: str) -> dict:
    """The layout of a document. Nothing for the file that has no template."""
    return data["template"]["documents"][name] if "template" in data else {}


def _first_page(data: dict) -> list[dict]:
    """The elements of the main document. Nothing for the file that has no template."""
    layout = _document(data, "main")
    return layout["first"]["elements"] if layout else []


def _add_band(data: dict, words: str) -> None:
    if elements := _first_page(data):
        styles = data["template"]["styles"]
        styles["band"] = {**next(iter(styles.values())), "size_pt": 9, "color": "#fafafa"}
        elements += [
            {"key": "stripe", "kind": "panel", "box": [0, 0, 210, 9], "fill": "#336699"},
            {"key": "edge", "kind": "rule", "box": [0, 9, 210, 1], "fill": "#abcdef"},
            {
                "key": "words",
                "kind": "text",
                "box": [10, 2, 190, 5],
                "text": words,
                "style": "band",
            },
        ]


@pytest.mark.parametrize(
    "words",
    [
        pytest.param("PAGE {page_number} // KEEP DRY", id="known words"),
        pytest.param("{doc_id} // PAGE {page_number} OF {page_count}", id="unknown words"),
    ],
)
def test_a_design_that_adds_a_band_gets_one_without_its_words(own_design, words: str) -> None:
    design = own_design("archive", lambda data: _add_band(data, words))
    before = page_sketch("archive", "A4", PrintedDocument("backup"))

    sketch = page_sketch(design, "A4", PrintedDocument("backup"))

    assert sketch.band is not None
    assert asdict(sketch.band) == {"fill": "#336699"}
    # The line at the edge of the band is not the one below the title.
    assert sketch.rule == before.rule
    added = [mark for mark in sketch.marks if mark not in before.marks]
    assert [(mark.kind, mark.colour) for mark in added] == [
        ("fill", "#336699"),
        ("fill", "#abcdef"),
    ]


def _add_parts(data: dict, *parts: dict) -> None:
    """Add parts to the first page of the main document, after all the others."""
    if elements := _first_page(data):
        styles = data["template"]["styles"]
        styles["added"] = {**next(iter(styles.values())), "size_pt": 10, "color": "#123456"}
        elements += [{"key": f"added-{number}", **part} for number, part in enumerate(parts)]


def _part(kind: str, x: float, y: float, width: float, height: float, **more: object) -> dict:
    return {"kind": kind, "box": [x, y, width, height], **more}


def test_what_a_design_adds_is_marked_where_it_stands(own_design) -> None:
    parts = (
        _part("panel", 21, 99, 42, 29.7, fill="#336699"),
        _part("panel", 84, 99, 42, 29.7, stroke="#abcdef"),
        _part("panel", 147, 99, 42, 29.7, fill="#fafafa", stroke="#aaaaaa"),
        _part("rule", 21, 148.5, 168, 0.594, fill="#775533"),
        _part("text", 21, 198, 168, 9, text="Keep this page dry", style="added"),
    )
    design = own_design("archive", lambda data: _add_parts(data, *parts))
    before = page_sketch("archive", "A4", PrintedDocument("backup"))

    marks = page_sketch(design, "A4", PrintedDocument("backup")).marks

    assert marks[: len(before.marks)] == before.marks
    *paint, words = marks[len(before.marks) :]
    assert [(mark.kind, mark.colour) for mark in paint] == [
        ("fill", "#336699"),
        ("frame", "#abcdef"),
        ("fill", "#fafafa"),
        ("frame", "#aaaaaa"),
        ("fill", "#775533"),
    ]
    assert [(m.x, m.y, m.width, m.height) for m in paint] == [
        pytest.approx(place)
        for place in (
            (0.1, 1 / 3, 0.2, 0.1),
            (0.4, 1 / 3, 0.2, 0.1),
            (0.7, 1 / 3, 0.2, 0.1),
            (0.7, 1 / 3, 0.2, 0.1),
            (0.1, 0.5, 0.8, 0.002),
        )
    ]
    assert (words.kind, words.colour) == ("words", "#123456")
    assert (words.x, words.y) == pytest.approx((0.1, 2 / 3))
    assert 0 < words.width < 0.8
    assert words.height == words.line > 0


@pytest.mark.parametrize("words", ["{doc_id}", "Original: {doc_id} of {nobody_knows}"])
def test_a_text_whose_words_are_not_known_yet_still_has_its_place(own_design, words: str) -> None:
    text = _part("text", 21, 198, 168, 9, text=words, style="added")
    design = own_design("archive", lambda data: _add_parts(data, text))

    mark = page_sketch(design, "A4", PrintedDocument("backup")).marks[-1]

    assert (mark.kind, mark.colour) == ("words", "#123456")
    assert (mark.x, mark.y) == pytest.approx((0.1, 2 / 3))
    assert 0 < mark.width < 0.8


@pytest.mark.parametrize("align,part_before", [("left", 0), ("center", 0.5), ("right", 1)])
def test_words_stand_on_the_side_where_the_design_wants_them(
    own_design, align: str, part_before: float
) -> None:
    text = _part("text", 21, 198, 168, 9, text="Keep dry", style="added", align=align)
    design = own_design("archive", lambda data: _add_parts(data, text))

    mark = page_sketch(design, "A4", PrintedDocument("backup")).marks[-1]

    assert mark.x - 0.1 == pytest.approx((0.8 - mark.width) * part_before)


def test_a_long_text_takes_more_lines_but_not_more_than_its_box(own_design) -> None:
    def text(count: int) -> dict:
        words = " ".join(["dry"] * count)
        return _part("text", 21, 198, 42, 29.7, text=words, style="added", fit="wrap")

    # The last one just fits, since its letters are narrow. Its length is guessed too high.
    thin = {**text(1), "text": " ".join(["lil"] * 60)}
    design = own_design("archive", lambda data: _add_parts(data, text(1), text(20), thin))

    short, longer, longest = page_sketch(design, "A4", PrintedDocument("backup")).marks[-3:]

    assert short.height == pytest.approx(short.line)
    assert short.height < longer.height < longest.height <= 0.1
    assert longer.width == longest.width == pytest.approx(0.2)


@pytest.mark.parametrize("name", ["recovery", "shard"])
def test_instructions_at_the_end_have_no_text_to_type(own_design, name: str) -> None:
    def add_instructions(data: dict) -> None:
        if layout := _document(data, name):
            layout["trailing"] = [layout["first"]]

    design = own_design("forge", add_instructions)

    before, last = (page_sketch(design, "A4", DOCUMENTS[name], n, 2) for n in (1, 2))

    assert last.body == "instructions"
    # Both pages have the same artwork. Only the one before the instructions has more on it.
    assert before.marks[: len(last.marks)] == last.marks
    assert any(mark.kind == "words" for mark in before.marks[len(last.marks) :])


def test_a_page_that_has_no_room_for_its_words_is_plain(own_design) -> None:
    words = _part("text", 21, 198, 42, 29.7, text="dry " * 900, style="added", fit="wrap")
    design = own_design("archive", lambda data: _add_parts(data, words))

    # Such a page is not printed at all.
    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")


def test_codes_fill_their_places_in_the_order_of_the_design(own_design) -> None:
    def number_backwards(data: dict) -> None:
        if elements := _first_page(data):
            elements[:] = [element for element in elements if element["key"] != "body"] + [
                {"key": f"code-{slot}", "kind": "image", "box": [x, 99, 42, 42], "qr_slot": slot}
                for slot, x in ((1, 105), (0, 21))
            ]

    design = own_design("archive", number_backwards)

    (code,) = page_sketch(design, "A4", PrintedDocument("backup", codes=1)).codes

    assert code.x == pytest.approx(21 / 210)


def test_a_design_that_drops_its_band_has_none(own_design) -> None:
    def drop(node: object) -> object:
        if isinstance(node, dict):
            return {key: drop(value) for key, value in node.items()}
        if isinstance(node, list):
            return [drop(item) for item in node if not _is_orange(item)]
        return node

    def _is_orange(item: object) -> bool:
        return isinstance(item, dict) and item.get("fill") == "#f2a20d"

    def drop_band(data: dict) -> None:
        data.update({key: drop(value) for key, value in data.items()})

    design = own_design("sentinel", drop_band)
    sketch = page_sketch(design, "A4", PrintedDocument("backup"))

    assert sketch.title == "MAIN DOCUMENT"
    assert sketch.band is None


def test_a_design_without_a_title_gives_a_plain_page(own_design) -> None:
    def forget_title(data: dict) -> None:
        if elements := _first_page(data):
            elements[:] = [
                {"key": "paper", "kind": "panel", "box": [0, 0, 210, 297], "fill": "#123456"}
            ]

    design = own_design("archive", forget_title)

    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")


def _without_main_layout(data: dict) -> None:
    if "template" in data:
        del data["template"]["documents"]["main"]


def _with_open_brace(data: dict) -> None:
    if elements := _first_page(data):
        style = next(iter(data["template"]["styles"]))
        elements.append(
            {"key": "more", "kind": "text", "box": [9, 99, 99, 5], "text": "a { b", "style": style}
        )


def _with_unknown_style(data: dict) -> None:
    _add_parts(data, _part("text", 9, 99, 99, 5, text="dry", style="nobody-has-this"))


def _lines_in(elements: list[dict]) -> Iterator[dict]:
    """How the lines of the text to type look, in whatever stack they are."""
    for element in elements:
        stack = element.get("stack", {})
        if "lines" in stack:
            yield stack["lines"]
        yield from _lines_in(stack.get("children", []))


def _with_unknown_style_of_a_sheet(data: dict) -> None:
    if layout := _document(data, "shard"):
        lines = next(_lines_in(layout["first"]["elements"]))
        lines["style"] = "nobody-has-this"


@pytest.mark.parametrize(
    "damage",
    [
        _without_main_layout,
        _with_open_brace,
        _with_unknown_style,
        _with_unknown_style_of_a_sheet,
        dict.clear,
    ],
)
def test_a_broken_design_gives_a_plain_page(own_design, damage: Callable[[dict], None]) -> None:
    design = own_design("archive", damage)

    assert _is_plain(page_sketch(design, "A4", PrintedDocument("backup")), "MAIN DOCUMENT")


def test_a_paper_that_a_design_does_not_print_on_gives_a_plain_page(own_design) -> None:
    def want_large_paper(data: dict) -> None:
        for support in data.get("page_support", {}).values():
            support["minimum_width_mm"] = 200

    design = own_design("archive", want_large_paper)

    assert page_sketch(design, "A4", PrintedDocument("backup")).paper == "#ffffff"
    assert _is_plain(page_sketch(design, "A5", PrintedDocument("backup")), "MAIN DOCUMENT")


def _asked_for(protocol: str) -> list[str]:
    """What the drawing side reads. It imports Textual, so its source is read instead."""
    tree = ast.parse(PICTURES.read_text(encoding="utf-8"))
    (found,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == protocol]
    return [node.name for node in found.body if isinstance(node, ast.FunctionDef)]


def test_a_page_has_everything_that_the_drawing_needs() -> None:
    page = page_sketch("sentinel", "A4", PrintedDocument("backup"))

    for protocol, thing in (
        ("PrintedPage", page),
        ("PrintedBand", page.band),
        ("PrintedCode", page.codes[0]),
        ("PrintedMark", page.marks[0]),
    ):
        assert _asked_for(protocol)
        assert [name for name in _asked_for(protocol) if not hasattr(thing, name)] == []
    # The drawing remembers finished pictures by their pages.
    assert hash(page) == hash(replace(page))
