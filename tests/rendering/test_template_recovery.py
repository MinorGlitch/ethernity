"""Recovery text wraps and paginates without losing words or fallback data."""

from __future__ import annotations

import json
import re
from contextlib import closing
from dataclasses import replace
from itertools import groupby, pairwise

import pytest
from pypdf import PdfReader
from scripts.render_visual_baselines import find_layout_content_overlaps

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.design_style import load_page_template
from ethernity.render.direct_pdf.artwork import Artwork
from ethernity.render.direct_pdf.components import TextBoxPlan
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.fallback_rows import LineRows
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.recovery_meta import (
    PASSPHRASE_PRINT_MODE_JSON_PARTS,
    decode_printed_passphrase,
)
from ethernity.render.template import Template
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import (
    MONO,
    ROW_MM,
    changed_design,
    document,
    lay_out,
    lay_out_document,
    lines_of,
    plain,
    width_for,
    words_of,
)
from tests.support.samples import A4, A5, DESIGNS, LETTER, PAPER_NAMES, paper_id

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


# Ordinary 24-word phrases are read back on all papers in the sample matrix.
# Stress both styles of continuation. JSON parts must preserve even the exact whitespace.
AMBIGUOUS = '  alpha  beta\tg"mma\np\u00e4\\s-' * 120


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize(
    "size,phrase",
    [
        pytest.param(A4, AMBIGUOUS, id="A4-json"),
        pytest.param(LETTER, AMBIGUOUS, id="LETTER-json"),
        pytest.param(A5, AMBIGUOUS, id="A5-json"),
        pytest.param(LETTER, "x" * 1500, id="LETTER-one-word"),
        pytest.param(A5, "x" * 1500, id="A5-one-word"),
    ],
)
def test_passphrase_wrapping_and_continuations_are_lossless(tmp_path, design, phrase, size):
    inputs = document(tmp_path, design, "recovery", phrase=phrase, paper=size)
    result = render_frames_to_pdf(inputs)
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="passphrase")
    pages = [page.extract_text() for page in PdfReader(inputs.output_path).pages]
    if design in {"archive", "ledger", "maritime"}:
        for text in pages:
            assert len(re.findall(r"\bPAGE \d+ / \d+\b", text.upper())) == 1
    if phrase == AMBIGUOUS:
        layout = result.layout_report
        assert layout is not None and not layout.overflow
        assert find_layout_content_overlaps(layout.pages) == (True, ())
        parts = tuple(re.findall(r'\b\d+/\d+\s+"(?:\\.|[^"\\\r\n])*"', "\n".join(pages)))
        assert len(parts) > 1
        assert (
            decode_printed_passphrase(parts, print_mode=PASSPHRASE_PRINT_MODE_JSON_PARTS) == phrase
        )


@pytest.mark.parametrize("size", (A4, A5), ids=paper_id)
def test_long_section_goes_on_from_a_full_first_page_of_forge(tmp_path, size):
    """The first page of Forge holds one section only, and this one takes many pages."""
    inputs = document(tmp_path, "forge", "recovery", payload_size=16000, paper=size)
    result = render_frames_to_pdf(inputs)
    assert result.document_summary.page_count > 1
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="large fallback")


@pytest.mark.parametrize("design", ("archive", "ledger", "maritime"))
@pytest.mark.parametrize("paper", PAPER_NAMES)
def test_recovery_cards_are_separated_and_numbering_continues(printed_sample, design, paper):
    sample = printed_sample(design, "recovery", paper)
    result, texts = sample.result, sample.texts
    assert len(texts) >= 2
    assert "Copy every line exactly" in texts[0]
    assert all("Copy every line exactly" not in t for t in texts[1:])
    assert all(text.upper().count("PAGE ") == 1 for text in texts)
    number = total = 0
    for page, text in zip(result.layout_report.pages, texts, strict=True):
        for line in text.splitlines():
            if line.strip() in ("AUTH FRAME", "MAIN FRAME"):
                number = 0
            label, separator, _ = line.partition(". ")
            if separator and label.strip().isdigit():
                number += 1
                total += 1
                assert int(label) == number
        _check_recovery_cards(page, design)

    assert total == result.document_summary.fallback_summary.emitted_line_count
    if paper == "A5":
        first = result.layout_report.pages[0]
        assert sum("-meta-box-" in c.component_id for c in first.components) == 2
    else:
        for page in result.layout_report.pages[1:]:
            identity = next(c.rect for c in page.components if c.component_id.endswith("-id"))
            created = next(c.rect for c in page.components if c.component_id.endswith("-created"))
            assert created.y_mm == pytest.approx(identity.y_mm)
            assert 0 < created.x_mm - identity.right_mm < 6


def _check_recovery_cards(page, design):
    cards = [
        c.rect
        for c in page.components
        if "fallback-section" in c.component_id
        and (design == "archive" or c.component_type == "panel")
    ]
    assert cards
    assert all(b.y_mm - a.bottom_mm >= 4 for a, b in pairwise(cards))
    body = [
        c for c in page.components if "-fallback-" in c.component_id and c.component_type == "text"
    ]
    for c in body:
        assert c.font_size_pt >= (7.5 if design == "archive" else 8)
        assert any(
            (card.x_mm <= c.rect.x_mm if design == "archive" else card.x_mm < c.rect.x_mm)
            and card.y_mm <= c.rect.y_mm
            and card.right_mm >= c.rect.right_mm
            and card.bottom_mm >= c.rect.bottom_mm
            for card in cards
        )


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("size", (A4, A5, LETTER), ids=paper_id)
def test_five_digit_fallback_number_fits_without_overlapping_payload(tmp_path, design, size):
    inputs = document(tmp_path, design, "recovery", paper=size)
    template = load_page_template(design, size)
    with closing(build_document_surface(inputs)) as surface:
        painter = Artwork(surface, template, PdfRect(0, 0, size.width_mm, size.height_mm))
        values = words_of(inputs, design, size) | {"page_number": 2, "page_count": 9}
        place = painter.rows_place(template.document("recovery").page(2), values, prefix="p2")
        (first, *_) = place.element.stack.lines.sizes
        short = LineRows(painter, place, first, values=values)
        rows = short.with_numbers_to(50000)
        row = rows.line("p2-fallback-0-0-0", "ybnd rfgh jkmn", 50000)

        (line,) = lines_of(row.place(PdfRect(0, 0, rows.cell_width_mm, rows.row_height_mm)))

        assert line.text == "50000. ybnd rfgh jkmn"
        assert not line.number.layout.overflow and not line.words.layout.overflow
        assert line.number.rect.right_mm < line.words.rect.x_mm
        label = surface.measure_text_width("50000.", line.number.fit.style)
        assert line.number.rect.width_mm >= label
        assert rows.row_height_mm == short.row_height_mm
        assert rows.number_width_mm > short.number_width_mm
        line_length = rows.line_length()
        assert line_length <= short.line_length()

    # With the widest line numbers, the continuation rows still have to hold
    # a maximum-size frame within the format's per-section line limit.
    largest = replace(inputs.frames[0], data=b"x" * MAX_MAIN_FRAME_DATA_BYTES)
    encoded_bits = len(encode_frame(largest)) * 8
    # Four base32 symbols plus one separator per group, with no trailing space.
    symbols_per_line = 4 * ((line_length + 1) // 5)
    assert symbols_per_line * MAX_FALLBACK_LINES * 5 >= encoded_bits


def _forge(change, change_template):
    """Return Forge on A4 with its template changed, and then its recovery document."""
    data = load_page_template("forge", A4).model_dump()
    change_template(data)
    change(data["documents"]["recovery"])
    return Template.model_validate_json(json.dumps(data))


def test_lines_of_a_row_stand_side_by_side_in_columns_of_one_width(tmp_path):
    inputs = document(tmp_path, "forge", "recovery", payload_size=900)
    lines = {line.key: line.words.rect for line in lines_of(lay_out_document(inputs).page())}
    left = lines["p1-fallback-0-1-0"]
    right = lines["p1-fallback-0-1-1"]

    assert (right.y_mm, right.width_mm) == pytest.approx((left.y_mm, left.width_mm))
    assert right.x_mm > left.right_mm


def test_recovery_page_without_a_stack_for_its_lines_is_refused(tmp_path, monkeypatch):
    def leave_out_rows(document):
        elements = document["continuation"]["elements"]
        document["continuation"]["elements"] = [e for e in elements if e["key"] != "fallback"]

    changed_design(monkeypatch, "forge", "recovery", leave_out_rows)

    with pytest.raises(ValueError, match="p2: this page has no stack that takes rows"):
        render_frames_to_pdf(document(tmp_path, "forge", "recovery"))


def test_recovery_page_with_rows_of_its_own_for_its_lines_is_refused(tmp_path, monkeypatch):
    def rows_of_its_own(document):
        stack = next(e for e in document["continuation"]["elements"] if e["key"] == "fallback")
        stack["stack"]["lines"] = None
        stack["stack"]["rows"] = {"row": {"key": "row", "kind": "panel", "height": 4}}

    changed_design(monkeypatch, "forge", "recovery", rows_of_its_own)

    with pytest.raises(
        ValueError, match="p2-fallback: a recovery page prints its text in a stack with lines"
    ):
        render_frames_to_pdf(document(tmp_path, "forge", "recovery"))


def test_passphrase_page_that_prints_no_passphrase_is_refused(tmp_path, monkeypatch):
    def leave_out_text(document):
        page = document["recovery"]["passphrase"]["page"]
        rule = {"key": "rule", "kind": "rule", "box": [10, 10, 50, 1], "fill": "#000000"}
        page["elements"] = [rule]

    changed_design(monkeypatch, "forge", "recovery", leave_out_text)

    with pytest.raises(ValueError, match="no text outside a stack that prints {continuation_text}"):
        render_frames_to_pdf(document(tmp_path, "forge", "recovery"))


def test_passphrase_page_with_its_passphrase_in_a_stack_is_refused(tmp_path, monkeypatch):
    def move_text_into_a_stack(document):
        page = document["recovery"]["passphrase"]["page"]
        text = {
            "key": "phrase",
            "kind": "text",
            "text": "{continuation_text}",
            "style": "recovery-value",
        }
        stack = {"key": "column", "kind": "stack", "box": [10, 10, 100, 100]}
        page["elements"] = [stack | {"stack": {"children": [text]}}]

    changed_design(monkeypatch, "forge", "recovery", move_text_into_a_stack)

    with pytest.raises(ValueError, match="no text outside a stack that prints {continuation_text}"):
        render_frames_to_pdf(document(tmp_path, "forge", "recovery"))


def _set_line_height(document):
    document["recovery"]["passphrase"]["line_height"] = 0


def _add_component_without_a_box(document):
    page = document["recovery"]["passphrase"]["page"]
    page["elements"] = [
        *page["elements"],
        {"key": "loose", "kind": "group", "box": [0, 0, 0, 0], "ref": "loose"},
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    (
        (_set_line_height, "line_height"),
        (_add_component_without_a_box, "component 'loose': element 'words': .* needs a box"),
    ),
)
def test_impossible_passphrase_page_is_refused_when_the_design_loads(change, message):
    """A long passphrase is rare: its page is checked when the design loads, not when it prints."""

    def with_component(data):
        words = {
            "key": "words",
            "kind": "text",
            "text": "Words",
            "style": next(iter(data["styles"])),
        }
        data["components"]["loose"] = [words]

    with pytest.raises(ValueError, match=message):
        _forge(change, with_component)


def _printed(tmp_path, monkeypatch, template, *payloads, design="archive", titled=True):
    """Lay out a recovery document; return its inputs, its plan, and what each page prints.

    A page is a list of (row, column, section, text), a title with no column. The text of
    a line is its number and its words, as a reader of the page copies them.
    """
    made = lay_out(tmp_path, monkeypatch, template, *payloads, design=design, titled=titled)
    pages = []
    for page in made.plan.page_plans:
        found = []
        for text in page.plans:
            name = re.fullmatch(r"p\d+-fallback-(\d+)-(\d+)-\d+-title", text.component_id)
            if name and isinstance(text, TextBoxPlan):
                found.append((int(name[2]), None, int(name[1]), text.lines[0].text))
        for line in lines_of(page.plans):
            section, row, column = (int(part) for part in line.key.split("-")[-3:])
            found.append((row, column, section, line.text))
        pages.append(sorted(found, key=lambda entry: (entry[0], entry[1] or 0)))
    return made.inputs, made.plan, pages


def _lines(pages):
    return [text for page in pages for _, column, _, text in page if column is not None]


def _groups(page):
    """Return how many groups each full line of a page holds."""
    return {
        len(text.split(". ", 1)[1].split()) for _, column, _, text in page if column is not None
    }


def _payload(pages, section):
    """Return the characters that the pages print for a section, without numbers and spaces."""
    return "".join(
        text.split(". ", 1)[1].replace(" ", "")
        for page in pages
        for _, column, found, text in page
        if column is not None and found == section
    )


# Two sections with a gap of one row share a page, and with three rows they do not.
@pytest.mark.parametrize(
    "columns,gap", ((1, 1), (2, 3)), ids=("one-column-gap-1", "two-columns-gap-3")
)
def test_gap_between_sections_is_kept_inside_a_page_and_dropped_at_its_top(
    tmp_path, monkeypatch, columns, gap
):
    payloads = (b"x",) * 5
    _, _, close = _printed(tmp_path, monkeypatch, plain(columns=columns), *payloads)

    _, plan, pages = _printed(tmp_path, monkeypatch, plain(columns=columns, gap=gap), *payloads)

    assert _lines(pages) == _lines(close)
    assert len(pages) >= len(close)
    assert plan.fallback_summary.consumed_section_count == 5
    for page in pages:
        assert page[0][0] == 0
        assert page[-1][0] < 24 // ROW_MM
        assert page[-1][1] is not None
        for (row, _, section, _), (next_row, _, next_section, _) in pairwise(page):
            if section != next_section:
                assert next_row - row == gap + 1


def _blocks(page):
    """Return the lines of a page in blocks: the lines of one section, as they are painted."""
    places = (
        (int(section), int(row), int(column), line)
        for line in page
        for section, row, column in [line.key.split("-")[-3:]]
    )
    return [list(block) for _, block in groupby(places, key=lambda place: place[0])]


@pytest.mark.parametrize("columns", (1, 2))
@pytest.mark.parametrize("titled", (True, False))
def test_lines_go_down_each_column_and_no_row_holds_two_that_follow_each_other(
    tmp_path, monkeypatch, columns, titled
):
    """Text that is copied from one row of a page arrives as one line, which no reader takes."""
    template = plain(columns=columns, gap=1)

    for size in (*range(1, 90, 6), 700):
        made = lay_out(tmp_path, monkeypatch, template, b"x" * size, b"y" * size, titled=titled)
        painted = [lines_of(page.plans) for page in made.plan.page_plans]

        numbers = [line.number.lines[0].text for page in painted for line in page]
        each = len(numbers) // 2
        assert numbers == [f"{number:02d}." for number in range(1, each + 1)] * 2
        for section, frame in enumerate(made.inputs.frames):
            words = (line.words.lines[0].text for page in painted for line in page)
            printed = "".join(list(words)[section * each :][:each]).replace(" ", "")
            assert printed == encode_zbase32(encode_frame(frame))
        for page in painted:
            for block in _blocks(page):
                places = [(row, column) for _, row, column, _ in block]
                rows = {row for row, _ in places}
                assert len(set(places)) == len(places)
                assert len(rows) == max(min(len(block), 2), -(-len(block) // columns))
                for (row, column), (next_row, next_column) in pairwise(places):
                    assert next_row != row
                    assert (next_row, next_column) in ((row + 1, column), (min(rows), column + 1))
                tops = {row: line.words.rect.y_mm for _, row, _, line in block}
                assert sorted(tops.values()) == [tops[row] for row in sorted(tops)]
                for _, row, column, line in block:
                    assert line.words.rect.y_mm == pytest.approx(tops[row])
                    assert (line.words.rect.x_mm > block[0][3].words.rect.right_mm) == (column > 0)
            blocks = [{row for _, row, _, _ in block} for block in _blocks(page)]
            assert sum(len(block) for block in blocks) == len(set().union(*blocks))


def test_numbers_continue_over_pages_and_a_title_stays_with_its_first_line(tmp_path, monkeypatch):
    template = plain((10, 40, 180, 12))

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 600, b"y" * 600)

    assert len(pages) > 4
    number = 0
    for page in pages:
        for index, (row, column, _, text) in enumerate(page):
            assert row == index
            if column is None:
                number = 0
                assert index + 1 < len(page)
                assert not text[0].isdigit()
            else:
                number += 1
                assert text.startswith(f"{number:02d}. ")


def test_title_that_would_end_a_page_starts_the_next_one(tmp_path, monkeypatch):
    whole = plain((10, 40, 180, 80))
    _, _, (only,) = _printed(tmp_path, monkeypatch, whole, b"first")
    template = plain((10, 40, 180, (len(only) + 1) * ROW_MM))

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"first", b"second")

    assert len(pages[0]) == len(only)
    assert [column for _, column, _, _ in pages[1][:2]] == [None, 0]
    assert pages[1][1][3].startswith("01. ")


def test_page_that_cannot_keep_a_title_with_its_first_line_is_refused(tmp_path, monkeypatch):
    template = plain((10, 40, 180, ROW_MM))

    with pytest.raises(
        ValueError,
        match="fallback: page 1 cannot keep p1-fallback-0-0-0 with the row after it",
    ):
        _printed(tmp_path, monkeypatch, template, b"x")


@pytest.mark.parametrize("titled", (True, False))
def test_page_without_room_for_a_row_is_refused(tmp_path, monkeypatch, titled):
    template = plain((10, 40, 180, ROW_MM - 1))

    refusal = (
        r"design '\w+', document 'recovery', paper A4 \(210 x 297 mm\):"
        " fallback: page 1 has no room for p1-fallback-0-0-0"
    )
    with pytest.raises(ValueError, match=refusal):
        _printed(tmp_path, monkeypatch, template, b"x", titled=titled)


@pytest.mark.parametrize("width", (140, 190))
def test_each_page_holds_the_rows_its_stack_has_room_for(tmp_path, monkeypatch, width):
    template = plain((10, 50, width, 30), (10, 40, width, 43))

    inputs, plan, pages = _printed(tmp_path, monkeypatch, template, b"x" * 4000)

    assert [len(page) for page in pages[:-1]] == [7, *[10] * (len(pages) - 2)]
    assert {len(line) for line in _lines(pages[:1])} == {len(_lines(pages)[0])}
    frame = inputs.frames[0]
    assert _payload(pages, 0) == encode_zbase32(encode_frame(frame))
    assert plan.fallback_summary.emitted_line_count == len(_lines(pages))


def test_wider_rows_hold_longer_lines_on_fewer_pages(tmp_path, monkeypatch):
    narrow = _printed(tmp_path, monkeypatch, plain((10, 50, 140, 100)), b"x" * 4000)[2]
    wide = _printed(tmp_path, monkeypatch, plain((10, 50, 190, 100)), b"x" * 4000)[2]

    assert len(_lines(wide)[0]) > len(_lines(narrow)[0])
    assert len(wide) < len(narrow)


def test_wider_later_pages_print_longer_lines_and_lose_nothing(tmp_path, monkeypatch):
    template = plain((10, 50, 120, 60), (10, 40, 190, 80))

    inputs, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 4000)

    assert len(pages) > 1
    first = {len(text) for text in _lines(pages[:1])}
    later = {len(text) for text in _lines(pages[1:-1])}
    assert len(first) == len(later) == 1
    assert max(later) > max(first)
    assert _payload(pages, 0) == encode_zbase32(encode_frame(inputs.frames[0]))


def test_longer_numbers_make_shorter_lines_on_the_pages_that_print_them(tmp_path, monkeypatch):
    template = plain((10, 40, width_for(16), 80))

    inputs, _, pages = _printed(tmp_path, monkeypatch, template, b"x" * 12_000)

    numbers = [int(text.split(". ")[0]) for text in _lines(pages)]
    assert numbers == list(range(1, len(numbers) + 1))
    longest = [int(_lines([page])[-1].split(". ")[0]) for page in pages[:-1]]
    assert longest[1] < 100 <= longest[-1]
    assert [_groups(page) for page in pages[:-1]] == [
        {16} if number < 100 else {15} for number in longest
    ]
    assert _payload(pages, 0) == encode_zbase32(encode_frame(inputs.frames[0]))


def test_first_page_with_longer_numbers_prints_shorter_lines(tmp_path, monkeypatch):
    small = MONO | {"size_pt": 6}
    rows = 105
    template = plain((10, 10, width_for(20, small), rows * 2.6), mono=small, row_mm=2.6)
    sparse = _printed(tmp_path, monkeypatch, template, b"s" * 3_000)[2]

    dense = _printed(tmp_path, monkeypatch, template, b"d" * 12_000)[2]

    assert len(sparse[0]) < 100 <= len(dense[0]) == rows
    assert _groups(sparse[0][:-1]) == {20}
    assert _groups(dense[0]) == {19}


def test_first_page_of_a_design_that_says_so_takes_one_section(tmp_path, monkeypatch):
    template = plain((10, 40, 180, 80), columns=2)

    _, _, pages = _printed(tmp_path, monkeypatch, template, b"x", b"y", b"z", design="forge")

    assert [{section for _, _, section, _ in page} for page in pages] == [{0}, {1, 2}]
    assert [column for _, column, _, _ in pages[1]] == [None, 0, None, 0]
