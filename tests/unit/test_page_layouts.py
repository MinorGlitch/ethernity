"""Which pages photos show, told from the places of their codes. A wrong page is never named."""

from __future__ import annotations

import random
from collections.abc import Sequence

import pytest

from ethernity.app.desk.opening.page_layouts import (
    PageLayout,
    Pages,
    Seen,
    pages_shown,
    printed_layouts,
)
from ethernity.page_sizes import PAPER_SIZES
from ethernity.render.backend_dispatch import plan_qr_pages
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import DOC_TYPE_MAIN

pytestmark = pytest.mark.slow

NINE, TWELVE = PageLayout(9, 9), PageLayout(12, 12)
Codes = list[int]

# What a camera can make of the pages of a backup: which pages, or parts of them, are in a photo.
SHAPES = ("one", "pairs", "first, then pairs", "threes", "fours", "halves")
GROUPS = {"pairs": 2, "first, then pairs": 2, "threes": 3, "fours": 4}
# Which codes of a photo are lost.
LOSSES = ("none", "some", "ends", "same end", "same start", "same end of full ones", "all but top")


TODAY = tuple(layout for layout in printed_layouts() if not layout.earlier)


def test_the_layouts_are_those_that_the_designs_print_and_have_printed() -> None:
    assert {(layout.first, layout.later) for layout in TODAY} == {
        (12, 12),
        (9, 9),
        (4, 9),
        (4, 4),
        (3, 4),
    }
    # Versions 1.0.1 to 1.2.0b1 only.
    assert {(it.first, it.later) for it in printed_layouts() if it.earlier} == {
        (9, 12),
        (7, 9),
        (6, 9),
    }


@pytest.mark.parametrize("layout", [it for it in printed_layouts() if it.earlier], ids=str)
@pytest.mark.parametrize("missing", [(), (1,), (3,), (6,)], ids=str)
def test_the_pages_of_an_earlier_version_get_no_numbers(
    layout: PageLayout, missing: tuple[int, ...]
) -> None:
    codes = range(layout.first + 5 * layout.later)

    assert pages_shown(len(codes), seen(codes, *missing, layout=layout), printed_layouts()) is None


def test_a_backup_of_an_earlier_version_is_not_given_the_pages_of_today() -> None:
    # Two pages of 9 and 12 codes, as 1.0.1 printed them. The last 3 codes were not read.
    photos = [(0, 8), (9, 17)]

    assert pages_shown(21, photos, printed_layouts()) is None
    assert pages_shown(21, photos, TODAY) == NINE.pages(21)


def test_the_codes_are_shared_out_as_the_core_prints_them() -> None:
    layouts = printed_layouts()
    for name, design in list_design_definitions().items():
        for paper in PAPER_SIZES.values():
            if not design.supports_page_size(DOC_TYPE_MAIN, paper):
                continue
            printed = plan_qr_pages(name, paper, DOC_TYPE_MAIN)
            layout = PageLayout(printed.first.capacity, printed.later.capacity)
            assert layout in layouts, (name, paper.name)
            for codes in range(1, 60):
                assert tuple(map(len, layout.pages(codes))) == printed.split(codes), (
                    name,
                    paper.name,
                    codes,
                )


@pytest.mark.parametrize(
    ("layout", "codes", "sizes"),
    [(PageLayout(4, 9), 23, [4, 9, 9, 1]), (NINE, 18, [9, 9]), (NINE, 5, [5])],
)
def test_a_layout_fills_page_after_page(layout: PageLayout, codes: int, sizes: list[int]) -> None:
    pages = layout.pages(codes)

    assert [len(page) for page in pages] == sizes
    assert [place for page in pages for place in page] == list(range(codes))


def seen(codes: Sequence[int], *missing: int, layout: PageLayout) -> list[Seen]:
    pages = layout.pages(len(codes))
    return [(page[0], page[-1]) for n, page in enumerate(pages, 1) if n not in missing]


MISSING = [(), (1,), (3,), (6,)]


@pytest.mark.parametrize("layout", [it for it in TODAY if it != TWELVE], ids=str)
@pytest.mark.parametrize("missing", MISSING, ids=str)
def test_the_pages_of_a_design_are_known_from_most_of_them(
    layout: PageLayout, missing: tuple[int, ...]
) -> None:
    codes = range(layout.first + 5 * layout.later)

    assert pages_shown(len(codes), seen(codes, *missing, layout=layout), printed_layouts()) == (
        layout.pages(len(codes))
    )


@pytest.mark.parametrize("missing", MISSING, ids=str)
def test_pages_of_twelve_codes_can_be_three_small_pages_each_and_get_no_number(
    missing: tuple[int, ...],
) -> None:
    codes = range(72)

    assert pages_shown(len(codes), seen(codes, *missing, layout=TWELVE), printed_layouts()) is None


def test_three_small_pages_in_each_photo_are_not_taken_for_one_large_page() -> None:
    # Pages 1 to 3 and 7 to 8 of a small paper with 4 codes a page. Pages 4 to 6 are missing.
    assert pages_shown(32, [(0, 11), (24, 31)], printed_layouts()) is None


@pytest.mark.parametrize(
    ("codes", "photos"),
    [
        (31, [(0, 11)]),
        (9, [(0, 3), (4, 8)]),  # Pages 1, and 2 with 3, of a small paper.
        (7, [(0, 3), (4, 6)]),  # Two halves of a page.
        (36, [(0, 5), (12, 17), (24, 29)]),
        (36, []),
    ],
    ids=["one page", "a page and a pair", "halves", "tops", "nothing"],
)
def test_photos_that_can_be_explained_in_two_ways_name_no_page(
    codes: int, photos: list[Seen]
) -> None:
    assert pages_shown(codes, photos, printed_layouts()) is None


def test_without_a_known_layout_no_page_is_named() -> None:
    assert pages_shown(27, seen(range(27), layout=NINE), ()) is None


def _photos_of(pages: Pages, shape: str) -> list[Codes]:
    single = [list(page) for page in pages]
    if shape == "halves":
        halves = [(page[: (len(page) + 1) // 2], page[(len(page) + 1) // 2 :]) for page in single]
        return [part for parts in halves for part in parts if part]
    if shape == "one":
        return single
    alone = shape == "first, then pairs"
    groups = [
        [code for page in single[start : start + GROUPS[shape]] for code in page]
        for start in range(alone, len(single), GROUPS[shape])
    ]
    return single[:alone] + groups


def _read(photo: Codes, loss: str, lost: int, full: int, chance: random.Random) -> Codes:
    if loss == "some":
        return [code for code in photo if chance.random() > lost / 10]
    if loss == "ends":
        return photo[chance.randint(0, 3) : len(photo) - chance.randint(0, 3)]
    if loss == "same end" or (loss == "same end of full ones" and len(photo) == full):
        return photo[:-lost]
    if loss == "same start":
        return photo[lost:]
    return photo[:lost] if loss == "all but top" else photo


@pytest.mark.parametrize("loss", LOSSES)
@pytest.mark.parametrize("shape", SHAPES)
def test_no_wrong_page_is_ever_named(shape: str, loss: str) -> None:
    chance = random.Random(f"{shape} {loss}")
    named = 0
    for _ in range(3000):
        layout = chance.choice(printed_layouts())
        codes = chance.randint(1, 80)
        pages = layout.pages(codes)
        lost = chance.randint(1, 6)
        read = [
            _read(photo, loss, lost, layout.later, chance) for photo in _photos_of(pages, shape)
        ]
        kept = [photo for photo in read if photo and chance.random() > 0.2]
        photos = [(photo[0], photo[-1]) for photo in kept]

        shown = pages_shown(codes, photos, printed_layouts())

        if shown is not None:
            named += 1
            assert shown == pages, (layout, codes, photos)
    if shape == "one" and loss == "none":
        # Of the five layouts of today, all but that of twelve codes, which three small pages
        # in a photo also explain. The three of earlier versions get no numbers.
        assert named > 1000
