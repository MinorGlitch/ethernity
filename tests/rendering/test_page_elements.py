"""The elements of a page, asked for before a document exists."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise
from statistics import median

import psutil
import pytest
from scripts import render_visual_baselines as baselines

from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import (
    plan_document_summary,
    plan_document_words,
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.design_style import load_page_template
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.direct_pdf.artwork import document_values
from ethernity.render.direct_pdf.document import build_surface
from ethernity.render.direct_pdf.metadata import recovery_fields
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin
from tests.rendering.external_design import INK, QR, write_design
from tests.support.samples import A4, A5, LETTER
from tests.support.template_samples import with_codes

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

DESIGNS = tuple(list_design_definitions())
TITLE = {"key": "title", "kind": "text", "box": [20, 20, 170, 8], "style": "body"}
SHEETS = ("shard", "signing_key_shard")
# The pages whose elements stand where they are printed, whatever their rows are.
PAGES_WITH_ROOM_OF_THEIR_OWN = tuple(
    (design, kind)
    for design, definition in list_design_definitions().items()
    for kind in ("main", "kit", "recovery", "kit_index")
    if definition.supports_doc_type(kind)
)
# What a page paints and does not count among its elements: the rows of its document, the
# ground that the engine rules behind a grid of codes, and lines.
ROWS = re.compile(r"p\d+-(fallback|inventory)-")
FALLBACK_TEXT = re.compile(r"p\d+-fallback-[\d-]+-(number|words)$")
FALLBACK_WORDS = re.compile(r"p\d+-fallback-[\d-]+-words$")
GRID_GROUND = re.compile(r"p\d+-grid-(background|[xy]-\d+)$")
counts_open_files = pytest.mark.skipif(
    not hasattr(psutil.Process, "num_fds"), reason="open files are counted on Unix only"
)


def open_files():
    return psutil.Process().num_fds()


def by_key(page):
    return {element.key.split("-", 1)[1]: element for element in page.elements}


def place(rect):
    return pytest.approx((rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm), abs=0.01)


def sample(tmp_path, design, kind, size):
    case = baselines.VisualBaselineCase(design, kind, size.name, size)
    return baselines.build_sample_inputs(case, tmp_path / "document.pdf")


def parts_of_pages(layout):
    """Return what each page of a printed document paints, by the name of the part."""
    return [{part["component_id"]: part for part in page["components"]} for page in layout["pages"]]


def printed_pages(tmp_path, inputs):
    """Print a document and return what each of its pages paints, by the name of the part."""
    report = tmp_path / "layout.json"
    render_frames_to_pdf(replace(inputs, layout_debug_json_path=report))
    return parts_of_pages(json.loads(report.read_text()))


def words_of(inputs, design, size):
    """Return the words that a document prints, by the names its design has for them."""
    kind = inputs.doc_type
    words = document_values(document_inputs.build_document_render_context(inputs, doc_type=kind))
    if kind == "recovery":
        layout = load_page_template(design, size).document(kind).recovery
        single_line = layout.passphrase.single_line
        words |= recovery_fields(inputs.recovery_meta, single_line_passphrase=single_line).values()
        words["print_mode"] = inputs.recovery_meta.passphrase_print_mode
    return words


def has_no_element(key, part):
    """Return whether a painted part is one that a page does not count among its elements."""
    return bool(part["component_type"] == "line" or ROWS.match(key) or GRID_GROUND.match(key))


def sides(rect):
    return tuple(rect[side] for side in ("x_mm", "y_mm", "width_mm", "height_mm"))


def holds(outer, inner):
    left, top, width, height = outer
    x, y, inner_width, inner_height = inner
    return (
        left <= x + 0.01
        and top <= y + 0.01
        and x + inner_width <= left + width + 0.01
        and y + inner_height <= top + height + 0.01
    )


@pytest.mark.parametrize("size", (A4, A5), ids=("A4", "A5"))
@pytest.mark.parametrize(("design", "kind"), PAGES_WITH_ROOM_OF_THEIR_OWN)
def test_elements_of_a_page_are_what_is_printed_and_where(
    tmp_path, printed_sample, design, kind, size
):
    codes = None
    if kind in ("main", "kit"):
        codes = plan_qr_pages(design, size, kind).first.capacity + 1
        inputs = with_codes(sample(tmp_path, design, kind, size), codes)
        printed = printed_pages(tmp_path, inputs)
    else:
        unchanged = printed_sample(design, kind, size)
        inputs, printed = unchanged.inputs, parts_of_pages(unchanged.layout())
    words = words_of(inputs, design, size)

    roles = []
    for number, parts in enumerate(printed, start=1):
        page = plan_page_elements(
            design, size, kind, words, page_number=number, page_count=len(printed), codes=codes
        )
        roles.append(page.role)

        places = {element.key: place(element.rect) for element in page.elements}
        assert len(places) == len(page.elements)
        assert places == {
            key: sides(part["rect"]) for key, part in parts.items() if not has_no_element(key, part)
        }
    assert roles[0] == "first" and set(roles[1:]) <= {"later", "trailing"}
    if codes is not None:
        assert roles[1] == "later"


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("kind", SHEETS)
@pytest.mark.parametrize("design", DESIGNS)
def test_sheet_has_its_printed_elements_and_the_room_its_rows_take(
    printed_sample, design, kind, size
):
    printed = printed_sample(design, kind, size)
    inputs = printed.inputs
    (parts,) = parts_of_pages(printed.layout())
    rows = [sides(part["rect"]) for key, part in parts.items() if ROWS.match(key)]

    page = plan_page_elements(design, size, kind, words_of(inputs, design, size))

    panels = {element.key: element for element in page.elements if element.kind == "panel"}
    around = [key for key in panels if all(holds(sides(parts[key]["rect"]), row) for row in rows)]
    assert rows and around
    for key in around:
        rect = panels[key].rect
        room = (rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm)
        assert all(holds(room, row) for row in rows), key
    assert {element.key for element in page.elements} == {
        key for key, part in parts.items() if not has_no_element(key, part)
    }


def assert_columns_hold_their_lines(columns, parts):
    """Compare the columns of a fallback text with the lines that a page of a document prints."""
    words = [sides(part["rect"]) for key, part in parts.items() if FALLBACK_WORDS.match(key)]
    texts = [sides(part["rect"]) for key, part in parts.items() if FALLBACK_TEXT.match(key)]
    lefts = sorted({round(x, 2) for x, *_ in words})
    assert len(columns) == len(lefts)
    for column, left in zip(columns, lefts, strict=True):
        rect = column.rect
        mine = [text for text in texts if rect.x_mm - 0.01 <= text[0] <= rect.right_mm]
        lines = sorted(y for x, y, *_ in words if round(x, 2) == left)
        assert min(x for x, *_ in mine) == pytest.approx(rect.x_mm, abs=0.01)
        assert max(x + width for x, _, width, _ in mine) == pytest.approx(rect.right_mm, abs=0.01)
        assert all(rect.y_mm <= y and y + height <= rect.bottom_mm for _, y, _, height in mine)
        steps = [below - above for above, below in pairwise(lines)]
        assert median(steps) == pytest.approx(column.line_mm, abs=0.01)


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("kind", SHEETS)
@pytest.mark.parametrize("design", DESIGNS)
def test_sheet_with_the_count_of_its_lines_is_what_is_printed(printed_sample, design, kind, size):
    printed = printed_sample(design, kind, size)
    inputs = printed.inputs
    (parts,) = parts_of_pages(printed.layout())
    lines = sum(1 for key in parts if FALLBACK_WORDS.match(key))

    page = plan_page_elements(design, size, kind, words_of(inputs, design, size), rows=lines)

    assert {element.key: place(element.rect) for element in page.elements} == {
        key: sides(part["rect"]) for key, part in parts.items() if not has_no_element(key, part)
    }
    assert_columns_hold_their_lines(page.columns, parts)


def test_sheet_that_cannot_hold_its_lines_is_refused():
    with pytest.raises(ValueError, match="document 'shard', paper A4.*no room for 900"):
        plan_page_elements("forge", A4, "shard", rows=900)


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("design", DESIGNS)
def test_guide_has_the_columns_of_its_text_below_its_recovery_details(printed_sample, design, size):
    guide = printed_sample(design, "recovery", size)
    inputs, printed = guide.inputs, parts_of_pages(guide.layout())
    context = document_inputs.build_document_render_context(inputs, doc_type="recovery")

    for number, parts in enumerate(printed[:2], start=1):
        page = plan_page_elements(
            design,
            size,
            "recovery",
            document_values(context),
            page_number=number,
            page_count=len(printed),
            recovery_meta=inputs.recovery_meta,
        )

        assert {element.key: place(element.rect) for element in page.elements} == {
            key: sides(part["rect"]) for key, part in parts.items() if not has_no_element(key, part)
        }
        assert_columns_hold_their_lines(page.columns, parts)
        heads = {element.key.rsplit("-head-", 1)[-1] for element in page.rows}
        assert heads == {
            key.rsplit("-head-", 1)[-1] for key in parts if ROWS.match(key) and "-head-" in key
        }


@pytest.mark.parametrize("size", (A4, A5), ids=("A4", "A5"))
@pytest.mark.parametrize("design", DESIGNS)
def test_guide_with_the_count_of_its_lines_has_columns_that_hold_them(design, size):
    full = plan_page_elements(design, size, "recovery")

    few = plan_page_elements(design, size, "recovery", rows=5)
    many = plan_page_elements(design, size, "recovery", rows=10_000)

    in_a_column = -(-5 // len(few.columns))
    assert len(few.columns) == len(full.columns)
    for column, whole in zip(few.columns, full.columns, strict=True):
        assert column.rect.height_mm == pytest.approx(in_a_column * column.line_mm, abs=0.01)
        assert column.rect.height_mm < whole.rect.height_mm
    assert many.columns == full.columns


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("design", ("forge", "sentinel"))
def test_inventory_has_its_rows(printed_sample, design, size):
    index = printed_sample(design, "kit_index", size)
    (parts, *_) = parts_of_pages(index.layout())
    count = len(index.inputs.context["inventory_rows"])

    page = plan_page_elements(design, size, "kit_index", rows=count)
    full = plan_page_elements(design, size, "kit_index")

    assert {element.key: place(element.rect) for element in page.rows} == {
        key: sides(part["rect"])
        for key, part in parts.items()
        if ROWS.match(key) and part["component_type"] != "line"
    }
    assert page.columns == () and len(full.rows) >= len(page.rows)


@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=("A4", "A5", "Letter"))
@pytest.mark.parametrize("kind", ("main", "kit"))
@pytest.mark.parametrize("design", DESIGNS)
def test_page_shows_the_codes_that_its_document_is_cut_into(design, kind, size):
    pages = plan_qr_pages(design, size, kind)

    def squares(number, codes):
        page = plan_page_elements(design, size, kind, page_number=number, codes=codes)
        shown = [element for element in page.elements if element.code is not None]
        assert [element.code for element in shown] == list(range(len(shown)))
        assert {element.kind for element in shown} <= {"image"}
        return [place(element.rect) for element in shown]

    def counted(number, codes):
        return [
            (square.x_mm, square.y_mm, square.width_mm, square.height_mm)
            for square in pages.squares(number, codes)
        ]

    one_more = pages.first.capacity + 1
    assert len(squares(1, None)) == pages.first.capacity
    assert len(squares(2, None)) == pages.later.capacity
    assert squares(1, 1) == counted(1, 1)
    assert squares(1, one_more) == counted(1, one_more)
    assert squares(2, one_more) == counted(2, one_more)
    assert squares(3, one_more) == []


@pytest.mark.parametrize("design", DESIGNS)
def test_pages_after_the_codes_of_a_kit_show_none(design):
    pages = plan_qr_pages(design, A4, "kit")
    assert pages.trailing

    last = plan_page_elements(design, A4, "kit", page_number=3, page_count=3)
    before = plan_page_elements(design, A4, "kit", page_number=3 - pages.trailing, page_count=3)
    unknown = plan_page_elements(design, A4, "kit", page_number=3)

    assert last.role == "trailing"
    assert not any(element.code is not None for element in last.elements)
    assert (before.role, unknown.role) == ("later", "later")
    assert any(element.code is not None for element in before.elements)


@pytest.mark.parametrize("size", (A4, A5), ids=("A4", "A5"))
@pytest.mark.parametrize("kind", SHEETS)
@pytest.mark.parametrize("design", DESIGNS)
def test_sheet_has_its_one_code_and_its_title(design, kind, size):
    words = {"copy_title": "Recovery sheet", "copy_title_upper": "RECOVERY SHEET"}

    page = plan_page_elements(design, size, kind, words)

    (code,) = [element for element in page.elements if element.code is not None]
    titles = [
        element
        for element in page.elements
        if {"copy_title", "copy_title_upper"} & set(element.fields)
    ]
    assert code.rect.width_mm == pytest.approx(code.rect.height_mm)
    assert 0 <= code.rect.x_mm and code.rect.right_mm <= size.width_mm
    assert 0 <= code.rect.y_mm and code.rect.bottom_mm <= size.height_mm
    assert titles and all(title.text in words.values() and title.ink for title in titles)


@pytest.mark.parametrize("size", (A4, LETTER), ids=("A4", "Letter"))
@pytest.mark.parametrize("design", ("archive", "ledger", "maritime"))
def test_guide_has_a_rule_across_the_page_below_its_title(design, size):
    page = plan_page_elements(design, size, "recovery")

    title = min(
        (element for element in page.elements if "copy_title_upper" in element.fields),
        key=lambda element: element.rect.y_mm,
    )
    rules = [
        element
        for element in page.elements
        if element.kind == "rule"
        and element.rect.width_mm >= size.width_mm * 0.6
        and title.rect.y_mm < element.rect.y_mm < size.height_mm * 0.3
    ]
    assert rules and all(rule.fill for rule in rules)


EVERY_KIND = ("main", "kit", "recovery", "kit_index", *SHEETS)
# An index says what to keep it apart from by the documents in its rows. Before it exists these
# words are the ones of an index that lists shards.
SAID_BY_THE_ROWS_OF_AN_INDEX = ("copy_header_guidance", "copy_footer_guidance", "copy_warning_body")


@pytest.mark.parametrize("kind", EVERY_KIND)
@pytest.mark.parametrize("design", DESIGNS)
def test_words_known_before_a_document_exists_are_the_ones_it_prints(tmp_path, design, kind):
    if not list_design_definitions()[design].supports_doc_type(kind):
        pytest.skip("the design has no such document")
    inputs = sample(tmp_path, design, kind, A4)
    printed = document_values(document_inputs.build_document_render_context(inputs, doc_type=kind))

    known = plan_document_words(
        kind, origin=inputs.origin, shard=inputs.shard, recovery_meta=inputs.recovery_meta
    )

    said_by_rows = SAID_BY_THE_ROWS_OF_AN_INDEX if kind == "kit_index" else ()
    same = {name: word for name, word in known.items() if not name.startswith(said_by_rows)}
    assert same and same.items() <= printed.items()
    assert known.keys() <= printed.keys()
    assert all(name.startswith(("copy_", "instruction")) for name in known)
    assert {"doc_id", "created_date", "generator", "shard_index"}.isdisjoint(known)


@pytest.mark.parametrize(("shards", "has_label"), [((2, 3), True), ((None, None), False)])
def test_guide_knows_the_name_of_its_count_of_shards_before_it_exists(shards, has_label):
    """The recovery details decide it: without them a design prints a label with no words."""
    needed, count = shards
    meta = build_recovery_meta(
        passphrase=None, quorum_threshold=needed, quorum_shares=count, signing_pub=bytes(32)
    )
    origin = DocumentOrigin(kind="root_backup")

    known = plan_document_words("recovery", origin=origin, recovery_meta=meta)

    assert ("copy_shards_needed_label" in known) == has_label
    assert ("copy_shards_needed_label_upper" in known) == has_label
    assert "copy_shards_needed_label" not in plan_document_words("recovery", origin=origin)


def test_pages_laid_out_by_several_threads_are_the_pages_laid_out_one_by_one():
    """Each thread measures with a surface of its own, which it keeps for the next page."""
    cases = [
        (design, size, kind)
        for design, kind in PAGES_WITH_ROOM_OF_THEIR_OWN
        for size in (A4, LETTER, A5)
    ]

    def lay_out(case):
        design, size, kind = case
        return plan_page_elements(design, size, kind, {"doc_id": "ab12"})

    one_by_one = [lay_out(case) for case in cases]
    with ThreadPoolExecutor(6) as threads:
        together = list(threads.map(lay_out, cases * 2))

    assert together == one_by_one * 2


def test_surface_that_measures_is_made_once_for_a_paper(monkeypatch):
    made = []

    def build(width, height):
        made.append((width, height))
        return build_surface(width, height)

    odd_paper = PaperSize("CUSTOM", "Custom", 201.5, 288.5)
    monkeypatch.setattr("ethernity.render.backend_dispatch.document.build_surface", build)

    pages = [plan_page_elements(DESIGNS[0], odd_paper, "main") for _ in range(3)]
    plan_qr_pages(DESIGNS[0], odd_paper, "main")

    assert made == [(201.5, 288.5)]
    assert pages[0] == pages[1] == pages[2]


@counts_open_files
def test_pages_laid_out_one_after_another_leave_no_more_files_open():
    def lay_out_every_page():
        for size in (A4, A5, LETTER):
            for design, kind in PAGES_WITH_ROOM_OF_THEIR_OWN:
                plan_page_elements(design, size, kind)
                if kind in ("main", "kit"):
                    plan_qr_pages(design, size, kind)

    # Each font is read when the first page that has it is measured.
    lay_out_every_page()
    before = open_files()

    for _ in range(3):
        lay_out_every_page()

    assert open_files() <= before


@counts_open_files
def test_papers_laid_out_one_after_another_leave_no_more_files_open():
    counts = []

    for number in range(24):
        odd_paper = PaperSize("CUSTOM", "Custom", 200.5 + number, 290.5 + number)
        plan_page_elements(DESIGNS[0], odd_paper, "main")
        counts.append(open_files())

    # A surface that is no longer kept for its paper closes the fonts that it read.
    assert max(counts[12:]) <= max(counts[:12])


@counts_open_files
@pytest.mark.parametrize("design", DESIGNS)
def test_documents_printed_and_counted_leave_no_more_files_open(tmp_path, design):
    inputs = sample(tmp_path, design, "main", A4)
    render_frames_to_pdf(inputs)
    plan_document_summary(inputs)
    before = open_files()

    for _ in range(3):
        render_frames_to_pdf(inputs)
        plan_document_summary(inputs)

    assert open_files() <= before


def test_text_says_its_words_when_all_of_them_are_given(tmp_path):
    design = write_design(
        tmp_path,
        [
            TITLE | {"text": "{copy_title_upper} of {doc_id}"},
            TITLE | {"key": "plain", "box": [20, 40, 170, 8], "text": "Keep this page"},
            QR,
        ],
    )

    some = by_key(plan_page_elements(design, A4, "main", {"copy_title_upper": "BACKUP"}))
    every = by_key(
        plan_page_elements(design, A4, "main", {"copy_title_upper": "BACKUP", "doc_id": "ab12"})
    )

    assert some["title"].fields == ("copy_title_upper", "doc_id")
    assert (some["title"].text, every["title"].text) == (None, "BACKUP of ab12")
    assert (some["title"].ink, some["title"].kind) == (INK, "text")
    assert place(some["title"].rect) == (20, 20, 170, 8)
    assert (some["plain"].fields, some["plain"].text) == ((), "Keep this page")
    assert (some["code"].code, some["code"].kind) == (0, "image")
    assert place(some["code"].rect) == (60, 200, 80, 80)


def test_element_shown_with_a_word_is_left_out_while_the_word_is_not_given(tmp_path):
    design = write_design(
        tmp_path,
        [
            TITLE | {"text": "{copy_subtitle}", "visible": "copy_subtitle"},
            TITLE | {"key": "always", "box": [20, 40, 170, 8], "text": "{copy_subtitle}"},
            QR,
        ],
    )

    without = by_key(plan_page_elements(design, A4, "main"))
    with_word = by_key(plan_page_elements(design, A4, "main", {"copy_subtitle": "Second copy"}))

    assert "title" not in without and without["always"].text is None
    assert (with_word["title"].text, with_word["always"].text) == ("Second copy", "Second copy")


def test_text_has_the_setting_that_its_design_gives_it(tmp_path):
    design = write_design(
        tmp_path,
        [
            TITLE | {"text": "Short", "font_size": 10, "line_height": 1.5, "align": "right"},
            TITLE | {"key": "long", "box": [20, 40, 170, 40], "text": "Long", "fit": "wrap"},
            QR,
        ],
    )

    parts = by_key(plan_page_elements(design, A4, "main"))

    title, long = parts["title"].setting, parts["long"].setting
    assert (title.align, title.wraps) == ("right", False)
    assert title.letters_mm == pytest.approx(10 * 25.4 / 72)
    assert title.line_mm == pytest.approx(title.letters_mm * 1.5)
    assert (long.align, long.wraps) == ("left", True)
    assert parts["code"].setting is None


def test_number_that_is_not_given_is_laid_out_as_a_number(tmp_path):
    text = "{page_number:02d} of {page_count:02d}, part {segment_count:03d}"
    design = write_design(tmp_path, [TITLE | {"text": text}, QR])

    unknown = by_key(plan_page_elements(design, A4, "main"))
    known = by_key(
        plan_page_elements(design, A4, "main", {"segment_count": 7}, page_number=1, page_count=4)
    )

    assert (unknown["title"].text, known["title"].text) == (None, "01 of 04, part 007")


def test_panel_rule_and_stack_have_their_colours_and_lines_are_left_out(tmp_path):
    stack = {
        "key": "box",
        "kind": "stack",
        "box": [20, 60, 100, 0],
        "fill": "#eeeeee",
        "stack": {
            "padding": [2, 2, 2, 2],
            "children": [{**TITLE, "box": [0, 0, 0, 0], "text": "In"}],
        },
    }
    design = write_design(
        tmp_path,
        [
            {"key": "paper", "kind": "panel", "box": [0, 0, 210, 297], "fill": "#fafafa"},
            {"key": "band", "kind": "panel", "box": [0, 0, 210, 30]}
            | {"fill": "#102030", "stroke": "#000000"},
            {"key": "rule", "kind": "rule", "box": [20, 35, 170, 0.3], "fill": "#405060"},
            {"key": "stroke", "kind": "line", "box": [20, 50, 170, 0.2], "fill": "#405060"}
            | {"line": [20, 50, 190, 50]},
            stack,
            QR,
        ],
    )

    page = plan_page_elements(design, A4, "main")
    parts = by_key(page)

    assert [element.key for element in page.elements] == [
        "p1-paper",
        "p1-band",
        "p1-rule",
        "p1-box",
        "p1-title",
        "p1-code",
    ]
    assert (parts["band"].kind, parts["band"].fill, parts["band"].stroke) == (
        "panel",
        "#102030",
        "#000000",
    )
    assert (parts["rule"].kind, parts["rule"].fill) == ("rule", "#405060")
    assert (parts["box"].kind, parts["box"].fill) == ("panel", "#eeeeee")
    assert parts["box"].rect.y_mm == 60 and parts["box"].rect.height_mm > 4
    assert parts["title"].rect.y_mm == pytest.approx(62)


def test_page_that_cannot_be_is_refused(tmp_path):
    design = write_design(tmp_path, [TITLE | {"text": "{copy_title:d}"}, QR])

    with pytest.raises(ValueError, match="there is no page 0"):
        plan_page_elements("archive", A4, "main", page_number=0)
    with pytest.raises(ValueError, match="there is no page 4 of 3"):
        plan_page_elements("archive", A4, "main", page_number=4, page_count=3)
    with pytest.raises(ValueError, match="does not support 'recovery'"):
        plan_page_elements(design, A4, "recovery")
    with pytest.raises(ValueError, match="page size|at least|support"):
        plan_page_elements("archive", PaperSize("CUSTOM", "Custom", 100, 140), "main")
    with pytest.raises(ValueError, match="design 'external', document 'main', paper A4.*page 1"):
        plan_page_elements(design, A4, "main", {"copy_title": "words"})
