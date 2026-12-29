"""Grids: cards for the QR codes of a page, as many as the room of their stack holds."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from scripts import render_visual_baselines as baselines

from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import (
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.designs import list_design_definitions
from ethernity.render.direct_pdf.document import build_document_surface
from ethernity.render.direct_pdf.engine import plan_document
from tests.support.documents import QR, inputs_for, load_elements, with_codes, write_design
from tests.support.samples import A4, A5, NARROW_PAPER, PRINTED_PAPERS, every_document

pytestmark = pytest.mark.usefixtures("reuse_qr_images")

CARD = [
    {"key": "frame", "kind": "panel", "box": [0, 0, 50, 60], "stroke": "#000000"},
    {"key": "code", "kind": "image", "box": [5, 5, 40, 40]},
    {"key": "number", "kind": "text", "box": [5, 48, 40, 8], "text": "{segment_number}"}
    | {"style": "body"},
]
COMPONENTS = {"card": CARD}
NOTE = "A note above the codes that takes the lines it needs before the grid has its room. "


def grid(key="codes", **settings):
    """Return a stack of cards: 50 x 60 mm as drawn, and never printed under 40 x 48 mm."""
    layout = {name: settings.pop(name) for name in ("direction",) if name in settings}
    cards = {
        "card": {"key": "card", "kind": "group", "ref": "card"},
        "largest": [50, 60],
        "smallest": [40, 48],
        "gap": [4, 4],
        **settings,
    }
    return {"key": key, "kind": "stack", "height": "fill", "stack": {**layout, "grid": cards}}


def body(*children, box=(15, 40, 180, 240), key="body"):
    layout = {"scale": "page", "children": list(children)}
    return {"key": key, "kind": "stack", "box": list(box), "stack": layout}


def note(text=NOTE, **settings):
    return {"key": "note", "kind": "text", "text": text, "style": "body", "fit": "wrap", **settings}


def planned(root, *elements, codes, size=A4):
    """Lay out a backup with this many codes; return the design and the plans of each page."""
    directory = write_design(root, list(elements), COMPONENTS)
    inputs = with_codes(inputs_for(directory, str(directory), "main", size=size), codes)
    pages = plan_document(build_document_surface(inputs), inputs).page_plans
    return directory, [{plan.component_id: plan for plan in page.plans} for page in pages]


def cards(page):
    return [plan.layout.rect for name, plan in page.items() if name.endswith("-frame")]


def box(rect):
    return (rect.x_mm, rect.y_mm, rect.width_mm, rect.height_mm)


def printed(plan):
    return [line.text for line in plan.lines]


def test_grid_has_as_many_cards_as_its_room_holds_at_their_smallest_size(tmp_path):
    design, (first, second) = planned(tmp_path, body(grid()), codes=18)

    frames = cards(first)
    assert (len(frames), len(cards(second))) == (16, 2)
    assert box(frames[0]) == pytest.approx((15, 40, 42, 57))
    assert box(frames[1]) == pytest.approx((61, 40, 42, 57))
    assert box(frames[4]) == pytest.approx((15, 101, 42, 57))
    assert frames[15].right_mm == pytest.approx(195)
    assert frames[15].bottom_mm == pytest.approx(280)
    # The drawing of a card is made smaller with it, and its code stays a square.
    assert box(first["p1-card-0-0-code"].rect) == pytest.approx((19.2, 46.95, 33.6, 33.6))
    assert printed(first["p1-card-0-0-number"]) == ["1"]
    assert printed(second["p2-card-1-0-number"]) == ["18"]
    assert plan_qr_pages(design, A4, "main").split(18) == (16, 2)


def test_card_is_printed_no_larger_than_it_is_drawn(tmp_path):
    cards_of_one_row = grid(smallest=[50, 60], horizontal="space_between", vertical="center")

    _, (page,) = planned(tmp_path, body(cards_of_one_row, box=(15, 40, 180, 100)), codes=3)

    frames = cards(page)
    assert [box(frame) for frame in frames] == [
        pytest.approx((15, 60, 50, 60)),
        pytest.approx((80, 60, 50, 60)),
        pytest.approx((145, 60, 50, 60)),
    ]


def test_grid_takes_the_room_that_the_children_before_it_leave(tmp_path):
    def laid_out(text):
        design, pages = planned(tmp_path, body(note(text), grid()), codes=17)
        return plan_qr_pages(design, A4, "main"), pages

    short, short_pages = laid_out("Short")
    long, long_pages = laid_out(NOTE * 14)

    text = long_pages[0]["p1-note"].layout.rect
    assert text.height_mm > 40
    assert cards(long_pages[0])[0].y_mm == pytest.approx(text.bottom_mm)
    assert cards(long_pages[0])[-1].bottom_mm <= 280.01
    assert (short.first.capacity, long.first.capacity) == (16, 12)
    assert [len(cards(page)) for page in short_pages] == [16, 1]
    assert [len(cards(page)) for page in long_pages] == [12, 5]
    assert (short.page_count(17), long.page_count(17)) == (2, 2)
    assert long.page_count(25) == 3


def test_grid_on_paper_larger_than_the_drawing_has_more_and_larger_cards(tmp_path):
    room = body(grid(smallest=[50, 60]), box=(10, 30, 128, 170))
    design = write_design(tmp_path, [room], COMPONENTS)
    style = json.loads((design / "style.json").read_text())
    style["template"]["reference_size"] = [A5.width_mm, A5.height_mm]
    (design / "style.json").write_text(json.dumps(style))

    as_drawn, larger = (plan_qr_pages(design, size, "main").first for size in (A5, A4))

    assert (as_drawn.capacity, larger.capacity) == (4, 9)
    assert box(as_drawn.cards(4)[0]) == pytest.approx((10, 30, 50, 60))
    assert box(larger.cards(9)[0])[2:] == pytest.approx((56.757, 76.367), abs=0.01)


def test_card_is_never_printed_smaller_than_the_smallest_of_its_grid(tmp_path):
    design, (page, _) = planned(tmp_path, body(grid()), codes=10, size=A5)

    # On A5 the page makes the drawing 35 x 42 mm: the cards stay 40 x 48 mm, and fewer fit.
    frames = cards(page)
    assert len(frames) == 9
    assert {(frame.width_mm, frame.height_mm) for frame in frames} == {(40, 48)}
    assert plan_qr_pages(design, A5, "main").first.capacity == 9


@pytest.mark.parametrize(
    ("size", "paper"),
    ((A5, r"paper A5 \(148 x 210 mm\)"), (NARROW_PAPER, r"paper CUSTOM \(190 x 285 mm\)")),
    ids=("A5", "NARROW"),
)
def test_page_with_no_room_for_one_card_is_refused_by_design_document_and_paper(
    tmp_path, size, paper
):
    wide = grid(largest=[180, 60], smallest=[175, 48])
    message = (
        f"design 'external', document 'main', {paper}: page 1 has no room for a QR code:"
        r" a room of [\d.]+ x [\d.]+ mm holds no item of 175\.0 x 48\.0 mm"
    )

    design, _ = planned(tmp_path, body(wide), codes=1)
    assert plan_qr_pages(design, A4, "main").first.capacity == 4

    with pytest.raises(ValueError, match=message):
        planned(tmp_path, body(wide), codes=1, size=size)
    with pytest.raises(ValueError, match=message):
        plan_qr_pages(design, size, "main")
    with pytest.raises(ValueError, match=message):
        plan_page_elements(design, size, "main")


def test_page_whose_other_children_leave_the_grid_no_room_is_refused(tmp_path):
    crowded = body(note(height=200), grid())

    message = (
        r"design 'external', document 'main', paper A4 \(210 x 297 mm\): page 1 has no room"
        r" for a QR code: a room of 180\.0 x 40\.0 mm holds no item of 40\.0 x 48\.0 mm"
    )
    with pytest.raises(ValueError, match=message):
        planned(tmp_path, crowded, codes=1)


def test_codes_fill_the_slots_of_a_page_before_its_grid(tmp_path):
    hero = {"key": "hero", "kind": "image", "box": [65, 30, 80, 80], "qr_slot": 0}
    row = body(grid(), box=(15, 120, 180, 60))

    design, (first, second) = planned(tmp_path, hero, row, codes=6)

    pages = plan_qr_pages(design, A4, "main")
    assert (pages.first.capacity, pages.split(6)) == (5, (5, 1))
    assert "p1-hero" in first and len(cards(first)) == 4
    assert printed(first["p1-card-0-0-number"]) == ["2"]
    assert "p2-hero" in second and cards(second) == []
    assert [box(square) for square in pages.squares(1, 6)] == [
        pytest.approx(box(first[name].rect))
        for name in ("p1-hero", *(f"p1-card-{index}-0-code" for index in range(4)))
    ]
    assert pages.squares(2, 6) == (pages.squares(1, 6)[0],)
    assert pages.squares(3, 6) == ()


@pytest.mark.parametrize(
    ("elements", "message"),
    (
        (
            [{**QR, "qr_slot": 0}, {**QR, "key": "other", "qr_slot": 2}],
            r"page 1: p1: its QR slots are \[0, 2\], not 0 to 1",
        ),
        (
            [body(grid(), box=(15, 40, 180, 100)), body(grid(), box=(15, 150, 180, 100), key="b")],
            "page 1: p1: a page has one grid, and this one has 2",
        ),
        ([note(box=[15, 40, 180, 20])], "page 1 has no place for a QR code"),
    ),
)
def test_page_that_cannot_count_its_codes_is_refused(tmp_path, elements, message):
    with pytest.raises(ValueError, match=f"design 'external', document 'main', .*: {message}"):
        planned(tmp_path, *elements, codes=1)


def _card(**settings):
    return {"key": "card", "kind": "group", "ref": "card", **settings}


def _grid_of_no_length():
    return {name: value for name, value in grid().items() if name != "height"}


@pytest.mark.parametrize(
    ("element", "message"),
    (
        (body(grid(card=_card(qr_slot=0))), "shows the code the grid gives it: no qr_slot"),
        (body(grid(card=_card(box=[0, 0, 50, 60]))), "as large as the grid makes it"),
        (body(grid(card=_card(height=60))), "as large as the grid makes it"),
        (body(grid(card=note())), "the card of a grid is a group or a stack"),
        (body(grid(smallest=[51, 48])), "smallest card of a grid is larger than its largest"),
        (body(grid(smallest=[0, 48])), "smallest"),
        (body(grid(horizontal="justify")), "horizontal"),
        (body(grid(columns=3)), "columns"),
        (body(grid(direction="across")), "a stack with a grid has no direction"),
        (body(grid(border_width=0)), "border_width"),
        (body(grid(padding=-1)), "padding"),
        (body(_grid_of_no_length()), "a grid has no content to measure"),
        (
            {**_grid_of_no_length(), "box": [15, 40, 180, 0]},
            "a stack with a grid has a box with a height, and takes no after or repeat",
        ),
    ),
)
def test_impossible_grid_is_refused_when_the_design_loads(tmp_path, element, message):
    with pytest.raises(ValueError, match=message):
        load_elements(tmp_path, element)


def test_code_in_a_slot_that_is_not_shown_is_refused(tmp_path):
    """A code without a place would be counted in the document and be on no page."""
    hidden = {"key": "code", "kind": "image", "box": [15, 20, 40, 40], "qr_slot": 0}
    hidden["visible"] = "shard_index"

    refusal = "the document has 3 QR codes and its pages show 2: code 1 is on no page"
    with pytest.raises(ValueError, match=refusal):
        planned(tmp_path, hidden, body(grid()), codes=3)


def test_code_that_is_shown_in_the_place_of_another_is_refused(tmp_path):
    """Two of two codes are on the page, and one of the document is on none."""
    hidden = {"key": "code", "kind": "image", "box": [15, 20, 40, 40], "qr_slot": 0}
    hidden["visible"] = "shard_index"
    second = {"key": "second", "kind": "image", "box": [15, 70, 40, 40], "qr_slot": 1}
    again = second | {"key": "again", "box": [15, 120, 40, 40]}

    refusal = (
        "design 'external', document 'main', paper A4 .*: the document has 2 QR codes and "
        "its pages show 2: code 1 is on no page, code 2 is there 2 times"
    )
    with pytest.raises(ValueError, match=refusal):
        planned(tmp_path, hidden, second, again, codes=2)


def test_stack_with_a_grid_and_children_is_refused_when_the_design_loads(tmp_path):
    both = grid()
    both["stack"]["children"] = [note()]

    with pytest.raises(ValueError, match="a stack has either children, rows, lines or a grid"):
        load_elements(tmp_path, body(both))


# The QR codes on the first page and on each later page, on A4, A5, Letter, 190 x 285 and
# 250 x 353 mm. They follow from the room a page leaves its grid, so they are written here.
CODES_ON_A_PAGE = {
    ("archive", "main"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("archive", "kit"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("forge", "main"): ("9/9", "4/4", "9/9", "4/4", "9/9"),
    ("forge", "kit"): ("6/6", "4/4", "6/6", "4/4", "9/9"),
    ("ledger", "main"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("ledger", "kit"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("maritime", "main"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("maritime", "kit"): ("12/12", "4/4", "12/12", "4/4", "15/15"),
    ("sentinel", "main"): ("4/9", "3/4", "4/9", "3/4", "4/9"),
    ("sentinel", "kit"): ("9/9", "4/4", "9/9", "4/4", "9/9"),
}


@pytest.mark.parametrize("design,kind", tuple(CODES_ON_A_PAGE))
def test_each_design_holds_its_number_of_codes_on_a_page(design, kind):
    held = []
    for size in PRINTED_PAPERS:
        pages = plan_qr_pages(design, size, kind)
        held.append(f"{pages.first.capacity}/{pages.later.capacity}")

    assert tuple(held) == CODES_ON_A_PAGE[design, kind]
    assert {name for name, _ in CODES_ON_A_PAGE} == set(list_design_definitions())


@pytest.mark.parametrize(
    "design,kind,size", every_document(kinds=("main", "kit"), papers=PRINTED_PAPERS)
)
def test_pages_are_counted_before_rendering_as_they_are_printed(tmp_path, design, kind, size):
    pages = plan_qr_pages(design, size, kind)
    codes = pages.first.capacity + 1
    case = baselines.VisualBaselineCase(design, kind, size.name, size)
    report = tmp_path / "layout.json"
    inputs = with_codes(baselines.build_sample_inputs(case, tmp_path / "document.pdf"), codes)

    render_frames_to_pdf(replace(inputs, layout_debug_json_path=report))

    pages_printed = json.loads(report.read_text())["pages"]
    assert pages.split(codes) == (pages.first.capacity, 1)
    assert pages.page_count(codes) == len(pages_printed)
    for number in (1, 2):
        images = [
            (part["rect"]["x_mm"], part["rect"]["y_mm"], part["rect"]["width_mm"])
            for part in pages_printed[number - 1]["components"]
            if part["component_type"] == "image"
        ]
        squares = [(s.x_mm, s.y_mm, s.width_mm) for s in pages.squares(number, codes)]
        assert sorted(images) == [pytest.approx(square) for square in sorted(squares)]


def test_only_a_backup_or_a_kit_has_pages_of_codes_to_count():
    with pytest.raises(ValueError, match="only a backup or a kit has pages of QR codes"):
        plan_qr_pages("archive", A4, "recovery")
    with pytest.raises(ValueError, match="page size|at least|support"):
        plan_qr_pages("archive", PaperSize("CUSTOM", "Custom", 100, 140), "main")
