"""Which pages photos show, told from the places of their codes. A wrong page is never named."""

from __future__ import annotations

import pytest
from hypothesis import given, settings, strategies as st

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
            # Before, at and after both the first and a later page boundary.
            for capacity in (layout.first, layout.first + 2 * layout.later):
                for codes in (capacity - 1, capacity, capacity + 1):
                    pages = layout.pages(codes)
                    assert tuple(map(len, pages)) == printed.split(codes)
                    assert [code for page in pages for code in page] == list(range(codes))


@pytest.mark.parametrize(
    ("layout", "missing"),
    [
        *((layout, None) for layout in printed_layouts()),
        (PageLayout(4, 9), 0),
        (NINE, 2),
        (PageLayout(3, 4), 5),
        (TWELVE, 2),
        (PageLayout(7, 9, earlier=True), 0),
    ],
    ids=str,
)
def test_complete_and_incomplete_scans_only_number_unambiguous_layouts(
    layout: PageLayout, missing: int | None
) -> None:
    codes = layout.first + 5 * layout.later
    pages = layout.pages(codes)
    scans = [(page[0], page[-1]) for i, page in enumerate(pages) if i != missing]
    # Three four-code pages can look like one twelve-code page.
    expected = None if layout.earlier or layout == TWELVE else pages
    assert pages_shown(codes, scans, printed_layouts()) == expected


def test_a_partial_last_page_can_identify_a_layout() -> None:
    assert pages_shown(13, [(0, 8), (9, 12)], printed_layouts()) == NINE.pages(13)
    assert pages_shown(13, [(0, 3), (4, 7), (8, 11), (12, 12)], printed_layouts()) == PageLayout(
        4, 4
    ).pages(13)


def test_two_pages_in_one_photo_and_half_a_page_in_another_are_ambiguous() -> None:
    photos = [(0, 8), (18, 20)]
    assert pages_shown(21, photos, (NINE,)) == NINE.pages(21)
    # In a layout with 3 codes on the first page and 6 thereafter, the same
    # photos show pages 1 and 2 side by side, then the bottom of page 4.
    assert pages_shown(21, photos, (NINE, PageLayout(3, 6))) is None


@pytest.mark.parametrize(
    ("codes", "photos"),
    [
        (1, []),  # No evidence even for a single code.
        (4, [(0, 2), (3, 3)]),  # One page split between two photos.
        (13, [(0, 5), (6, 12)]),  # Earlier layout.
        (23, [(4, 12), (13, 21)]),  # Only two of four pages.
        (25, [(1, 11), (12, 23), (24, 24)]),  # Cropped group of three small pages.
        (32, [(0, 11), (24, 31)]),  # Pages 1-3 and 7-8 in two photos.
        (31, [(0, 11)]),
        (9, [(0, 3), (4, 8)]),  # Pages 1, and 2 with 3, of a small paper.
        (7, [(0, 3), (4, 6)]),  # Two halves of a page.
        (36, [(0, 5), (12, 17), (24, 29)]),
        (36, []),
    ],
    ids=[
        "one unseen",
        "split",
        "old",
        "too few",
        "cropped group",
        "two groups",
        "one page",
        "a page and a pair",
        "halves",
        "tops",
        "nothing",
    ],
)
def test_photos_that_can_be_explained_in_two_ways_name_no_page(
    codes: int, photos: list[Seen]
) -> None:
    assert pages_shown(codes, photos, printed_layouts()) is None


def test_without_a_known_layout_no_page_is_named() -> None:
    assert pages_shown(27, [(0, 8), (9, 17), (18, 26)], ()) is None


def _photos(pages: Pages, group_size: int, first_alone: bool) -> list[range]:
    if not group_size:
        # A camera sees a page in halves.
        return [
            half for p in pages for half in (p[: (len(p) + 1) // 2], p[(len(p) + 1) // 2 :]) if half
        ]
    start = int(first_alone)
    photos = list(pages[:start])
    for offset in range(start, len(pages), group_size):
        group = pages[offset : offset + group_size]
        photos.append(range(group[0].start, group[-1].stop))
    return photos


@settings(max_examples=500, deadline=None, derandomize=True)
@given(
    layout=st.sampled_from(printed_layouts()),
    codes=st.integers(1, 80),
    group_size=st.integers(0, 4),
    first_alone=st.booleans(),
    data=st.data(),
)
def test_cropped_or_missing_photos_never_name_the_wrong_page(
    layout: PageLayout, codes: int, group_size: int, first_alone: bool, data: st.DataObject
) -> None:
    pages = layout.pages(codes)
    photos = _photos(pages, group_size, first_alone)
    # Only the first and last readable codes reach page inference. Losing codes
    # inside those endpoints has no effect on the input.
    edges = st.tuples(st.integers(0, 6), st.integers(0, 6))
    common = data.draw(st.one_of(st.none(), edges), label="same crop across all photos")
    omit = data.draw(st.sets(st.integers(0, len(photos) - 1), max_size=min(len(photos), 3)))
    seen = []
    for i, photo in enumerate(photos):
        if i in omit:
            continue
        left, right = common if common is not None else data.draw(edges)
        if left + right < len(photo):
            seen.append((photo[left], photo[-1 - right]))

    shown = pages_shown(codes, seen, printed_layouts())
    assert shown is None or shown == pages
