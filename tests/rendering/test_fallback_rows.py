"""Every fallback line is printed by one row: its number, a gap, and its words."""

from __future__ import annotations

import json
import re
from contextlib import closing
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

import pytest

from ethernity.encoding.framing import encode_frame
from ethernity.encoding.zbase32 import ZBASE32_ALPHABET, encode_zbase32
from ethernity.render.direct_pdf import fallback_layout
from ethernity.render.direct_pdf.document import build_surface
from ethernity.render.template import Template
from ethernity.render.types import FallbackSection
from tests.support.documents import (
    GAP_MM,
    MONO,
    ROW_MM,
    lay_out,
    lay_out_document,
    lines_of,
    plain,
    sample_document,
    shard_layouts,
    width_for,
)
from tests.support.samples import (
    A4,
    A5,
    LETTER,
    PAPERS,
    every_document,
)

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

# The most that a design keeps free at the end of a line.
MOST_SAFETY_MM = 0.6
NEAR_MM = 1e-6


TYPED_LAYOUTS = (*every_document(kinds=("recovery",), papers=PAPERS), *shard_layouts())


@pytest.fixture(scope="module")
def surface():
    """Measure the planned text independently using the bundled fonts."""
    with closing(build_surface(A4.width_mm, A4.height_mm)) as surface:
        yield surface


def _place(line):
    """Return the section of a line and the row it is printed in."""
    numbers = [int(part) for part in re.findall(r"\d+", line.key.split("-fallback-")[1])]
    return (numbers[0], numbers[1]) if len(numbers) == 3 else (0, numbers[0])


def _numbered_rows(page):
    """Match the two pieces of each line in paint order, without decoding row coordinates."""
    parts = {c.component_id: c for c in page.components if "-fallback-" in c.component_id}
    return [
        (parts[key.removesuffix("words") + "number"], words)
        for key, words in parts.items()
        if key.endswith("-words")
    ]


def _check_full_lines(rows):
    """All but the last line of a frame fill the same number of whole groups."""
    groups = set()
    for (_, words), (following, _) in pairwise(rows):
        if following.text_lines[0].text == "01.":
            continue
        (line,) = words.text_lines
        groups.add(len(line.text.split()))
        # On these monospaced lines, another group needs a space and four letters.
        # Measure the actual print instead of fitting the alphabet again.
        width = words.used_rect.width_mm
        remaining = words.rect.width_mm - width
        assert -NEAR_MM <= remaining < 5 * width / len(line.text) + MOST_SAFETY_MM
    assert len(groups) <= 1
    return groups


def _check_columns(rows):
    """Each column starts at one x position and has a constant pitch within a frame."""
    columns = {}
    pitches = []
    for number, words in rows:
        (label,), (line,) = number.text_lines, words.text_lines
        assert re.fullmatch(r"\d{2,5}\.", label.text)
        assert not number.overflow and not words.overflow
        assert number.used_rect.right_mm == pytest.approx(number.rect.right_mm)
        assert number.rect.right_mm < words.rect.x_mm
        assert label.baseline_y_mm == pytest.approx(line.baseline_y_mm, abs=NEAR_MM)
        column = columns.setdefault(round(words.rect.x_mm, 3), [])
        if column and label.text != "01.":
            pitches.append(line.baseline_y_mm - column[-1][1].text_lines[0].baseline_y_mm)
        column.append((number, words))

    assert len({number.font_size_pt for number, _ in rows}) <= 1
    assert len({round(number.rect.width_mm, 6) for number, _ in rows}) <= 1
    for column in columns.values():
        assert len({round(number.rect.x_mm, 6) for number, _ in column}) == 1
        assert len({round(words.rect.right_mm, 6) for _, words in column}) == 1
    if pitches:
        assert min(pitches) > 0
        assert max(pitches) - min(pitches) < NEAR_MM


def test_forge_refits_each_page_at_lines_100_and_1000_without_losing_text():
    inputs = sample_document(Path("not-written.pdf"), "forge", "recovery", A4)
    frame = replace(inputs.frames[1], data=bytes(range(251)) * 100)
    inputs = replace(
        inputs, frames=(frame,), fallback_sections=(FallbackSection("MAIN FRAME", frame),)
    )
    pages = lay_out_document(inputs).report.pages

    expected = encode_zbase32(encode_frame(frame))
    number = offset = 0
    for page in pages:
        rows = _numbered_rows(page)
        widest = max(label.used_rect.width_mm for label, _ in rows)
        # Every row reserves room for the longest number on its page.
        groups = 10 if number + len(rows) < 100 else 9
        for label, words in rows:
            number += 1
            assert label.text_lines[0].text == f"{number:02d}."
            assert not label.overflow and not words.overflow
            assert label.rect.width_mm == pytest.approx(widest)
            line = words.text_lines[0].text.replace(" ", "")
            assert line and line == expected[offset : offset + 4 * groups]
            offset += len(line)
    assert number > 1000
    assert offset == len(expected)


# Full groups beside numbers of two and three digits in Forge's two columns.
FORGE_GROUPS = {A4: {2: {10}, 3: {9}}, LETTER: {2: {10}, 3: {10}}}


@pytest.mark.parametrize("design,kind,size", TYPED_LAYOUTS)
def test_lines_of_a_document_keep_their_columns_their_length_and_their_pitch(
    printed_sample, design, kind, size
):
    sample = printed_sample(design, kind, size)
    groups = {}
    for page in sample.result.layout_report.pages:
        rows = _numbered_rows(page)
        _check_columns(rows)
        # A heading can need a wider column than the longest printed number.
        if rows and not any(key.endswith("-head-number-name") for key in page.component_ids):
            widest = max(label.used_rect.width_mm for label, _ in rows)
            assert rows[0][0].rect.width_mm == pytest.approx(widest)
        full = _check_full_lines(rows)
        if full:
            digits = max(len(label.text_lines[0].text) - 1 for label, _ in rows)
            groups.setdefault(digits, set()).update(full)
    assert groups
    if design == "forge" and kind == "recovery" and size in FORGE_GROUPS:
        assert groups == FORGE_GROUPS[size]


# The papers on which Sentinel prints a rule under each row of its first page.
RULED = (A4, LETTER)


@pytest.mark.parametrize(
    "design,kind,size", every_document(designs=("sentinel",), kinds=("recovery",), papers=RULED)
)
def test_line_stands_in_the_middle_between_the_rules_of_its_row(design, kind, size, surface):
    inputs = sample_document(Path("not-written.pdf"), design, kind, size)
    first = lay_out_document(inputs).page()

    rules = {
        plan.component_id.removesuffix("-rule"): plan.rect
        for plan in first
        if plan.component_id.endswith("-rule")
    }
    lines = lines_of(first)
    assert len(lines) > 3
    for upper, lower in pairwise(lines):
        if _place(upper)[0] != _place(lower)[0]:
            continue
        top, bottom = rules[upper.key].bottom_mm, rules[lower.key].bottom_mm
        words = lower.words
        ink = surface.text_ink_metrics(ZBASE32_ALPHABET, words.fit.style)
        middle = words.lines[0].baseline_y_mm - (ink.ascent_mm - ink.descent_mm) / 2
        assert middle == pytest.approx((top + bottom) / 2, abs=0.01)


BOX = (10, 40, 120, 60)
ROBOTO = {"family": "Roboto Mono", "size_pt": 7, "color": "#000000"}


def test_number_starts_its_row_and_the_words_take_the_rest(tmp_path, monkeypatch, surface):
    template = plain(BOX, lines={"padding": [1, 3, 1, 5], "gap": 2})

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 300)

    lines = lines_of(made.page())
    assert len(lines) > 3
    for line in lines:
        label = surface.measure_text_width("00.", line.number.fit.style)
        assert line.number.rect.x_mm == pytest.approx(10 + 5)
        assert line.number.rect.width_mm == pytest.approx(label)
        assert line.words.rect.x_mm == pytest.approx(10 + 5 + label + 2)
        assert line.words.rect.right_mm == pytest.approx(10 + 120 - 3)


@pytest.mark.parametrize("mono", (MONO, ROBOTO), ids=("core-font", "font-file"))
def test_line_stands_in_the_middle_of_its_padded_row_whatever_its_letters(
    tmp_path, monkeypatch, mono, surface
):
    above, below = 0.5, 2.5
    template = plain(BOX, mono=mono, lines={"padding": [above, 0, below, 0]})

    # Lines of one letter: "y" reaches under the baseline, the other stays on it.
    payload = b"\x00" * 150 + b"\x84\x21\x08\x42\x10" * 30

    made = lay_out(tmp_path, monkeypatch, template, payload)

    lines = lines_of(made.page())
    falls = [
        lower.words.lines[0].baseline_y_mm - upper.words.lines[0].baseline_y_mm
        for upper, lower in pairwise(lines)
    ]
    assert max(falls) - min(falls) < NEAR_MM
    letters = {frozenset(line.words.lines[0].text.replace(" ", "")) for line in lines}
    assert frozenset("y") in letters
    assert any(len(found) == 1 and found <= set("enor") for found in letters)
    row_mm = falls[0]
    ink = surface.text_ink_metrics(ZBASE32_ALPHABET, lines[0].words.fit.style)
    for line in lines:
        top = 40 + _place(line)[1] * row_mm
        middle = line.words.lines[0].baseline_y_mm - (ink.ascent_mm - ink.descent_mm) / 2
        assert middle == pytest.approx(top + above + (row_mm - above - below) / 2, abs=NEAR_MM)
        assert line.number.lines[0].baseline_y_mm == pytest.approx(
            line.words.lines[0].baseline_y_mm
        )


def _scaled_with_the_page(template, **settings):
    """Return a document of ``plain`` whose stacks take the scale of the page."""
    data = json.loads(template.model_dump_json()) | settings
    for page in ("first", "continuation"):
        data["documents"]["recovery"][page]["elements"][0]["stack"]["scale"] = "page"
    return Template.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("scaled", (True, False), ids=("scale_height", "one-height"))
def test_rows_are_lower_on_lower_paper_only_if_the_design_says_so(
    tmp_path, monkeypatch, scaled, surface
):
    lower = LETTER.height_mm / A4.height_mm
    plan = plain(BOX, lines={"padding": [1, 0, 1, 0], "scale_height": scaled})
    template = _scaled_with_the_page(plan)

    def pitch_and_line(size):
        made = lay_out(tmp_path, monkeypatch, template, b"x" * 200, size=size)
        first, second, *_ = lines_of(made.page())
        ink = surface.text_ink_metrics(ZBASE32_ALPHABET, first.words.fit.style)
        fall = second.words.lines[0].baseline_y_mm - first.words.lines[0].baseline_y_mm
        top = BOX[1] * size.height_mm / A4.height_mm + _place(first)[1] * fall
        middle = first.words.lines[0].baseline_y_mm - (ink.ascent_mm - ink.descent_mm) / 2
        return fall, middle - top, first.words.fit.style.size_pt

    on_a4, on_letter = pitch_and_line(A4), pitch_and_line(LETTER)

    assert on_letter[0] == pytest.approx(on_a4[0] * (lower if scaled else 1))
    assert on_letter[1] == pytest.approx(on_letter[0] / 2)
    assert on_letter[2] == on_a4[2] == 7


def test_rows_are_wider_and_no_higher_on_paper_larger_than_the_drawing(tmp_path, monkeypatch):
    rows = plain((10, 40, 120, 60), lines={"padding": [1, 0, 1, 0], "scale_height": True})
    template = _scaled_with_the_page(rows, reference_size=[A5.width_mm, A5.height_mm])

    def pitch_and_width(size):
        made = lay_out(tmp_path, monkeypatch, template, b"x" * 200, size=size)
        first, second, *_ = lines_of(made.page())
        fall = second.words.lines[0].baseline_y_mm - first.words.lines[0].baseline_y_mm
        return fall, first.words.rect.width_mm

    pitch, width = pitch_and_width(A5)
    for larger in (A4, LETTER):
        fall, wider = pitch_and_width(larger)
        assert fall == pytest.approx(pitch)
        assert wider > width * 1.4


def test_number_column_is_as_wide_as_the_longest_number_of_its_page(tmp_path, monkeypatch, surface):
    made = lay_out(tmp_path, monkeypatch, plain((10, 40, 150, 80)), b"x" * 12_000)

    digits = []
    for page in made.plan.page_plans:
        lines = lines_of(page.plans)
        longest = max(len(line.number.lines[0].text) for line in lines)
        label = surface.measure_text_width("0" * (longest - 1) + ".", lines[0].number.fit.style)
        for line in lines:
            assert line.number.rect.x_mm == pytest.approx(10)
            assert line.number.rect.width_mm == pytest.approx(label)
            assert line.words.rect.x_mm == pytest.approx(10 + label + GAP_MM)
        digits.append(longest - 1)
    assert digits[0] == 2 and digits[-1] == 3


@pytest.mark.parametrize("groups", (1, 2, 9))
def test_row_holds_the_groups_that_fit_its_words_and_no_fewer(tmp_path, monkeypatch, groups):
    template = plain((10, 40, width_for(groups), 80))

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 60)

    printed = [len(line.words.lines[0].text.split()) for line in lines_of(made.page())]
    assert set(printed[:-1]) == {groups}
    assert all(not line.words.layout.overflow for line in lines_of(made.page()))


def test_row_without_room_for_one_group_is_refused_by_name(tmp_path, monkeypatch):
    template = plain((10, 40, width_for(1) - 1, 80))

    with pytest.raises(
        ValueError,
        match=(
            r"design 'archive', document 'recovery', paper A4 \(210 x 297 mm\): p1-lines:"
            r" a row 1\d\.\d mm wide has no room for one group of a fallback line at 7 pt"
        ),
    ):
        lay_out(tmp_path, monkeypatch, template, b"x")


def test_text_of_more_lines_than_the_format_allows_is_refused_by_name(tmp_path, monkeypatch):
    monkeypatch.setattr(fallback_layout, "MAX_FALLBACK_LINES", 3)

    with pytest.raises(
        ValueError,
        match=(
            r"design 'archive', document 'recovery', paper A4 \(210 x 297 mm\):"
            " fallback text exceeds line_count"
        ),
    ):
        lay_out(tmp_path, monkeypatch, plain(BOX), b"x" * 300)


@pytest.mark.parametrize(
    ("number_pt", "printed_pt", "width"),
    ((12, 9, 14), (7, 6.5, 12)),
    ids=("in-proportion", "never-under-6.5"),
)
def test_narrow_row_prints_its_lines_at_the_next_size_with_numbers_to_match(
    tmp_path, monkeypatch, number_pt, printed_pt, width
):
    words = MONO | {"size_pt": 8}
    styles = {"number": MONO | {"size_pt": number_pt}}
    settings = {"number_style": "number", "sizes": [{}, {"font_size": 6}]}
    wide = plain((10, 40, 100, 80), mono=words, styles=styles, lines=settings)
    narrow = plain((10, 40, width, 80), mono=words, styles=styles, lines=settings)

    at_first = lines_of(lay_out(tmp_path, monkeypatch, wide, b"x").page())[0]
    at_next = lines_of(lay_out(tmp_path, monkeypatch, narrow, b"x").page())[0]

    assert (at_first.words.fit.style.size_pt, at_first.number.fit.style.size_pt) == (8, number_pt)
    assert (at_next.words.fit.style.size_pt, at_next.number.fit.style.size_pt) == (6, printed_pt)
    assert not at_next.words.layout.overflow and not at_next.number.layout.overflow


TWO_SIZES = {"sizes": [{"font_size": 24}, {"font_size": 6}]}


@pytest.mark.parametrize("width", (17, 21.5))
def test_row_with_less_room_than_one_letter_prints_its_lines_at_the_next_size(
    tmp_path, monkeypatch, width
):
    """At 24 pt the number leaves the words a fraction of a millimetre; at 6 pt a group fits."""
    template = plain((10, 40, width, 200), lines=TWO_SIZES)

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 200)

    lines = lines_of(made.page())
    assert len(lines) > 3
    assert {line.words.fit.style.size_pt for line in lines} == {6}
    assert all(not line.words.layout.overflow for line in lines)


@pytest.mark.parametrize("width", (0.5, 6, 10))
def test_row_too_narrow_at_every_size_is_refused_by_name_at_the_last(tmp_path, monkeypatch, width):
    template = plain((10, 40, width, 200), lines=TWO_SIZES)

    with pytest.raises(
        ValueError,
        match=(
            r"design 'archive', document 'recovery', paper A4 \(210 x 297 mm\): p1-lines:"
            rf" a row {width:.1f} mm wide has no room for one group of a fallback line at 6 pt"
        ),
    ):
        lay_out(tmp_path, monkeypatch, template, b"x" * 200)


def test_lines_without_a_number_style_start_their_rows_with_the_words(tmp_path, monkeypatch):
    template = plain(BOX, lines={"number_style": None, "padding": [1, 0, 1, 4]})

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 300)

    lines = lines_of(made.page())
    assert len(lines) > 3
    assert all(line.number is None for line in lines)
    assert all(line.words.rect.x_mm == pytest.approx(10 + 4) for line in lines)
    assert not [plan for plan in made.page() if plan.component_id.endswith("-number")]


def test_head_names_the_columns_over_them_and_takes_its_room_from_the_rows(
    tmp_path, monkeypatch, surface
):
    head = {"style": "mono", "number": "NUMBER", "words": "WORDS", "padding": [0, 0, 1, 0]}
    bare = lay_out(tmp_path, monkeypatch, plain(BOX), b"x" * 4000)

    made = lay_out(tmp_path, monkeypatch, plain(BOX, lines={"head": head}), b"x" * 4000)

    lines = lines_of(made.page())
    number = made.part(1, "-fallback-head-number-name")
    words = made.part(1, "-fallback-head-words-name")
    assert (number.lines[0].text, words.lines[0].text) == ("NUMBER", "WORDS")
    assert number.rect.x_mm == pytest.approx(lines[0].number.rect.x_mm)
    assert number.rect.width_mm == pytest.approx(lines[0].number.rect.width_mm)
    assert number.rect.width_mm >= surface.measure_text_width("NUMBER", number.fit.style)
    assert words.rect.x_mm == pytest.approx(lines[0].words.rect.x_mm)
    assert words.rect.bottom_mm + 1 <= min(line.words.rect.y_mm for line in lines)
    assert len(lines) == len(lines_of(bare.page())) - 1
    assert made.part(2, "-fallback-head-words-name").rect.y_mm == pytest.approx(words.rect.y_mm)


def test_element_after_the_words_ends_each_row(tmp_path, monkeypatch):
    tick = {"key": "tick", "kind": "panel", "width": 10, "stroke": "#000000"}
    head = {"style": "mono", "after": "CHECK"}
    template = plain(BOX, lines={"padding": [1, 3, 1, 0], "after": tick, "head": head})

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 300)

    lines = lines_of(made.page())
    ticks = [plan.rect for plan in made.page() if plan.component_id.endswith("-tick")]
    assert len(ticks) == len(lines) > 3
    for line, box in zip(lines, ticks, strict=True):
        assert box.right_mm == pytest.approx(10 + 120 - 3)
        assert box.width_mm == pytest.approx(10)
        assert line.words.rect.right_mm == pytest.approx(box.x_mm - GAP_MM)
    name = made.part(1, "-fallback-head-after-name")
    assert (name.rect.x_mm, name.rect.width_mm) == pytest.approx((ticks[0].x_mm, 10))


def test_element_after_the_words_prints_the_words_of_its_document(tmp_path, monkeypatch):
    mark = {"key": "mark", "kind": "text", "width": 30, "style": "mono", "text": "{doc_id}"}
    template = plain(BOX, lines={"padding": [1, 3, 1, 0], "after": mark})

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 300)

    marks = [plan for plan in made.page() if plan.component_id.endswith("-mark")]
    assert len(marks) == len(lines_of(made.page())) > 3
    assert {plan.lines[0].text for plan in marks} == {str(made.inputs.context["doc_id"])}


def test_mistake_in_the_element_after_the_words_is_named_as_it_is(tmp_path, monkeypatch):
    mark = {"key": "mark", "kind": "text", "width": 30, "style": "mono", "text": "{nope}"}
    template = plain(BOX, lines={"padding": [1, 3, 1, 0], "after": mark})

    with pytest.raises(ValueError, match=r"-mark: this document has no \{nope\}$") as refused:
        lay_out(tmp_path, monkeypatch, template, b"x" * 300)
    assert "no room" not in str(refused.value)


def test_card_of_a_section_lies_behind_its_rows_and_no_others(tmp_path, monkeypatch):
    card = {"key": "card", "kind": "panel", "fill": "#eeeeee"}
    template = plain(BOX, gap=1, lines={"section": card})

    made = lay_out(tmp_path, monkeypatch, template, b"x" * 100, b"y" * 100)

    page = made.page()
    cards = [plan for plan in page if plan.component_id.endswith("-card")]
    assert len(cards) == 2
    assert cards[0].rect.bottom_mm + ROW_MM - 0.1 < cards[1].rect.y_mm
    lines = lines_of(page)
    assert {_place(line)[0] for line in lines} == {0, 1}
    for line in lines:
        panel = cards[_place(line)[0]]
        assert page.index(panel) < min(page.index(line.number), page.index(line.words))
        card = panel.rect
        assert card.y_mm <= line.words.rect.y_mm
        assert line.words.rect.bottom_mm <= card.bottom_mm
        assert (card.x_mm, card.right_mm) == pytest.approx((10, 130))


def test_rows_that_fill_share_out_the_room_and_empty_rows_are_ruled(tmp_path, monkeypatch):
    settings = {"rule": "#000000", "fill_rows": True, "empty_rows": True}
    template = plain((10, 40, 120, 30), lines=settings)

    made = lay_out(tmp_path, monkeypatch, template, b"x")

    lines = lines_of(made.page())
    rules = sorted(
        plan.rect.bottom_mm for plan in made.page() if plan.component_id.endswith("-rule")
    )
    rows = 30 // ROW_MM
    assert 0 < len(lines) < rows - 1
    assert len(rules) == rows - 1
    assert rules == pytest.approx([40 + 30 / rows * row for row in range(2, rows + 1)])
    falls = [
        lower.words.lines[0].baseline_y_mm - upper.words.lines[0].baseline_y_mm
        for upper, lower in pairwise(lines)
    ]
    assert falls == pytest.approx([30 / rows] * len(falls))


@pytest.mark.parametrize("align", ("left", "words", "center"))
def test_title_of_a_section_stands_where_the_design_says(tmp_path, monkeypatch, align):
    settings = {"title_align": align, "padding": [1, 3, 1, 5]}

    made = lay_out(tmp_path, monkeypatch, plain(BOX, lines=settings), b"x" * 60)

    title = made.part(1, "-title").lines[0]
    line = lines_of(made.page())[0]
    assert title.text == "FRAME 0"
    if align == "center":
        assert title.x_mm + title.width_mm / 2 == pytest.approx(10 + (5 + 120 - 3) / 2)
    else:
        start = line.number if align == "left" else line.words
        assert title.x_mm == pytest.approx(start.rect.x_mm)


def test_panels_lie_behind_the_title_and_the_words(tmp_path, monkeypatch):
    settings = {
        "title_fill": "#eeeeee",
        "words_stroke": "#000000",
        "words_padding": [0.5, 2, 0.5, 1],
        "padding": [1, 3, 1, 5],
    }

    made = lay_out(tmp_path, monkeypatch, plain(BOX, lines=settings), b"x" * 60)

    page = made.page()
    title_box = made.part(1, "-title-box")
    assert page.index(title_box) < page.index(made.part(1, "-title"))
    title = title_box.rect
    assert (title.x_mm, title.right_mm) == pytest.approx((10, 130))
    boxes = [plan for plan in page if plan.component_id.endswith("-words-box")]
    for line, panel in zip(lines_of(page), boxes, strict=True):
        assert page.index(panel) < page.index(line.words)
        box = panel.rect
        label = line.number.rect
        assert box.x_mm == pytest.approx(label.right_mm + GAP_MM)
        assert box.right_mm == pytest.approx(10 + 120 - 3)
        assert line.words.rect.x_mm == pytest.approx(box.x_mm + 1)
        assert line.words.rect.right_mm == pytest.approx(box.right_mm - 2)
        assert box.y_mm < line.words.rect.y_mm < line.words.rect.bottom_mm < box.bottom_mm


def _lines(**settings):
    return {"style": "mono", "title_style": "mono"} | settings


@pytest.mark.parametrize(
    ("stack", "message"),
    (
        ({"lines": _lines(sizes=[])}, "at least 1 item"),
        ({"lines": _lines(sizes=[{"font_size": 5.9}])}, "greater than or equal to 6"),
        ({"lines": _lines(sizes=[{"columns": 3}])}, "less than or equal to 2"),
        (
            {"lines": _lines(after={"key": "tick", "kind": "panel", "width": "fill"})},
            "after 'tick': the element after the words has a width",
        ),
        (
            {"lines": _lines(number_style="mono", head={"style": "mono", "after": "CHECK"})},
            "a head names what stands after the words: the rows have nothing",
        ),
        (
            {"lines": _lines(head={"style": "mono", "number": "NO"})},
            "a head names the numbers: the lines are not numbered",
        ),
        ({"lines": _lines(), "direction": "across"}, "rows run down the page"),
        (
            {"lines": _lines(), "children": [{"key": "rule", "kind": "rule", "height": 1}]},
            "a stack has either children, rows, lines or a grid",
        ),
    ),
)
def test_impossible_lines_are_refused_when_the_design_loads(stack, message):
    element = {"key": "lines", "kind": "stack", "box": [10, 40, 120, 60], "stack": stack}
    template = {
        "styles": {"mono": MONO},
        "documents": {"shard": {"first": {"elements": [element]}}},
    }

    with pytest.raises(ValueError, match=message):
        Template.model_validate_json(json.dumps(template))


_MARK = {"key": "mark", "kind": "text", "width": 30, "style": "mono"}
_TICK = {"key": "tick", "kind": "panel", "width": 10, "stroke": "#000000"}
_NOTE = {"key": "note", "kind": "text", "box": [0, 0, 30, 4], "style": "mono"}


@pytest.mark.parametrize(
    ("lines", "named"),
    (
        ({"after": _MARK | {"text": "page {page_number}"}}, "element 'mark'"),
        ({"after": _MARK | {"text": "of {page_count:02d}"}}, "element 'mark'"),
        ({"head": {"style": "mono", "words": "PAGE {page_number}"}}, "head"),
        ({"head": {"style": "mono", "number": "{page_count}"}}, "head"),
        ({"after": _TICK, "head": {"style": "mono", "after": "{page_number}"}}, "head"),
        ({"section": {"key": "card", "kind": "group", "ref": "card"}}, "element 'note'"),
    ),
    ids=("after", "after-count", "head-words", "head-number", "head-after", "section-component"),
)
def test_rows_cannot_print_the_number_of_their_page(lines, named):
    """Rows are made before the pages are cut, so they would print "1 of 1" on every page."""
    stack = {"lines": _lines(number_style="mono") | lines}
    element = {"key": "lines", "kind": "stack", "box": [10, 40, 120, 60], "stack": stack}
    template = {
        "styles": {"mono": MONO},
        "components": {"card": [_NOTE | {"text": "{page_number} / {page_count}"}]},
        "documents": {"shard": {"first": {"elements": [element]}}},
    }

    with pytest.raises(
        ValueError,
        match=(
            rf"{named}: the rows of fallback lines are made before their pages are counted:"
            r" they cannot print \{page_number\} or \{page_count\}"
        ),
    ):
        Template.model_validate_json(json.dumps(template))


@pytest.mark.parametrize("text", ("{payload}", "{number:02d}."))
def test_text_of_a_design_cannot_print_a_fallback_line(text):
    element = {"key": "line", "kind": "text", "box": [10, 40, 120, 4], "style": "mono"}
    template = {
        "styles": {"mono": MONO},
        "documents": {"shard": {"first": {"elements": [element | {"text": text}]}}},
    }

    with pytest.raises(
        ValueError,
        match="a fallback line is printed by the lines of a stack, not by a text of the design",
    ):
        Template.model_validate_json(json.dumps(template))
