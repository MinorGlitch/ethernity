"""Positions that affect which page or code the desk says it checked."""

from dataclasses import replace
from itertools import combinations

import pytest
from hypothesis import given, strategies as st
from textual.geometry import Region

from ethernity.app.desk.pictures.layout import printed_layout
from ethernity.app.desk.pictures.press import grid_layout
from ethernity.app.desk.pictures.small_codes import small_codes
from ethernity.app.desk.printing.page_sketch import PrintedDocument, page_sketch
from ethernity.jobs.shared.documents import DocumentKind

A4 = 297 / 210


@given(
    pages=st.lists(st.integers(1, 200), min_size=1, max_size=12).map(tuple),
    width=st.integers(61, 200),
    height=st.integers(27, 75),
)
def test_the_press_fits_all_pdfs_without_overlapping_labels(
    pages: tuple[int, ...], width: int, height: int
) -> None:
    grid = grid_layout(pages, (9,) * len(pages), A4, width, height)
    assert grid.size.width <= width and grid.size.height <= height
    assert sum(grid.pdfs) == len(pages)
    assert len(grid.groups) == len(grid.pdfs)
    labels = [Region(g.x, g.y, g.width, 1) for g in grid.groups]
    assert all(label.width >= 9 for label in labels)
    assert not any(a.overlaps(b) for a, b in combinations(labels, 2))


def test_grouping_hundreds_of_sheets_keeps_signing_keys_separate() -> None:
    kinds: tuple[DocumentKind, ...] = ("backup", *("sheet",) * 255, *("signing_sheet",) * 50)
    pages = (9, *(1,) * (len(kinds) - 1))
    grid = grid_layout(pages, (9,) * len(pages), A4, 61, 27, kinds)
    assert grid.pdfs == (1, 255, 50)
    assert grid.size.width <= 61 and grid.size.height <= 27


@pytest.mark.parametrize("design", ["archive", "sentinel"])
def test_scanned_codes_keep_their_slots_when_only_part_of_the_page_is_present(design: str) -> None:
    page = page_sketch(design, "A4", PrintedDocument("backup"))
    # A missing code in the middle must not shift later marks one position to the left.
    partial = replace(page, codes=(page.codes[0], page.codes[-1]))
    small = small_codes(page.codes, page.codes, 18, 25)
    few = small_codes(partial.codes, page.codes, 18, 25)
    assert small is not None and few is not None
    assert few.places == (small.places[0], small.places[-1])

    full = printed_layout(page, (32, 46), 0, 44, page)
    last = printed_layout(partial, (32, 46), 0, 44, page)
    assert last.codes == (full.codes[0], full.codes[-1])
    for bounds, codes in ((Region(0, 0, 18, 25), small.places), (Region(0, 0, 32, 44), full.codes)):
        assert len(codes) == len(page.codes)
        assert all(bounds.contains_region(code) for code in codes)
        assert not any(a.overlaps(b) for a, b in combinations(codes, 2))


def test_too_little_room_omits_codes_instead_of_merging_them() -> None:
    codes = page_sketch("archive", "A4", PrintedDocument("backup"), 2).codes
    # Four rows of codes just fit beneath the band on A4. Letter is one half line shorter.
    assert small_codes(codes, codes, 7, 9, goes_up=True) is None
    assert small_codes(codes, codes, 7, 10, goes_up=True) is not None
