"""Where the codes of small pages are, in every design and at every width that has squares."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import combinations, product
from typing import Literal

import pytest

from ethernity.app.desk.drawing import half_lines
from ethernity.app.desk.pictures import PrintedCode
from ethernity.app.desk.small_codes import Codes, SmallCodes, small_codes
from ethernity.render.types import ShardPosition
from ethernity.tasks.page_sketch import PrintedDocument, page_sketch
from tests.support.samples import DESIGNS

# A wider page is drawn as it is printed.
WIDTHS = range(4, 23)
A4, LETTER = 297 / 210, 11 / 8.5


def codes_of(design: str, number: int, count: int | None = None, paper: str = "A4") -> Codes:
    """The codes of a page. The backup has ``count`` of them in all, or as many as fit."""

    printed = PrintedDocument("backup", made_by="backup", codes=count)
    return tuple(page_sketch(design, paper, printed, number).codes)


def shard_of(design: str, kind: Literal["sheet", "signing_sheet"]) -> Codes:
    place = ShardPosition(index=1, total=3, threshold=2)
    return tuple(page_sketch(design, "A4", PrintedDocument(kind, sheet=place), 1, 1).codes)


def laid_out(codes: Codes, full: Codes, width: int, ratio: float = A4) -> SmallCodes | None:
    """At the usual height, or higher up when nothing else fits or is in the middle."""

    rows = half_lines(width, ratio)
    ways = [small_codes(codes, full, width, rows, goes_up=goes_up) for goes_up in (False, True)]
    return max(filter(None, ways), key=lambda way: way.is_centred, default=None)


def middle(code: PrintedCode) -> tuple[float, float]:
    return code.x + code.width / 2, code.y + code.height / 2


def check_squares_of_a_full_page(codes: Codes, ratio: float) -> None:
    has_room = [width for width in WIDTHS if laid_out(codes, codes, width, ratio)]
    # From the first width with room for them on, they always have room, but for codes of two sizes.
    assert has_room and has_room[0] <= 8
    assert len({round(code.width, 2) for code in codes}) == 2 or len(has_room) >= 15
    for width in has_room:
        found = laid_out(codes, codes, width, ratio)
        assert found is not None and len(found.places) == len(codes)
        for one, other in combinations(found.places, 2):
            assert not one.grow((1, 1, 1, 1)).overlaps(other)
        usual = [place for place in found.places if place.width == found.side]
        lefts = sorted({place.x for place in usual})
        assert len(lefts) == 3
        assert lefts[1] - lefts[0] == lefts[2] - lefts[1]
        free = lefts[0], width - lefts[-1] - found.side
        # An even number of cells can't always be shared out alike. The picture takes a width at
        # which it can.
        assert free[0] >= 1 and 0 <= free[1] - free[0] <= 1
        assert found.is_centred == (free[0] == free[1])


@pytest.mark.parametrize("design", DESIGNS)
def test_the_squares_of_a_full_page_stand_evenly_and_do_not_touch(
    design: str, subtests: pytest.Subtests
) -> None:
    for number, (paper, ratio) in product((1, 2), (("A4", A4), ("LETTER", LETTER))):
        with subtests.test(number=number, paper=paper):
            check_squares_of_a_full_page(codes_of(design, number, paper=paper), ratio)


@pytest.mark.parametrize("design", DESIGNS)
def test_a_centred_width_is_never_more_than_a_cell_away(design: str) -> None:
    codes = codes_of(design, 2)
    centred = [width for width in WIDTHS if (at := laid_out(codes, codes, width)) and at.is_centred]
    assert all(other - one <= 2 for one, other in zip(centred, centred[1:], strict=False))


def check_code_of_a_shard(codes: Codes) -> None:
    (code,) = codes
    for width in WIDTHS:
        found = laid_out(codes, codes, width)
        if found is None:
            assert width < 7
            continue
        (place,) = found.places
        across = middle(code)[0]
        if abs(across - 0.5) < 0.02:
            assert place.x == width - place.right
        else:
            assert abs(place.x + place.width / 2 - across * width) <= 1
        assert abs(place.y - code.y * half_lines(width, A4)) <= 2


@pytest.mark.parametrize("design", DESIGNS)
def test_the_code_of_a_shard_is_where_it_is_printed(design: str, subtests: pytest.Subtests) -> None:
    kinds: tuple[Literal["sheet", "signing_sheet"], ...] = ("sheet", "signing_sheet")
    for kind in kinds:
        with subtests.test(kind=kind):
            check_code_of_a_shard(shard_of(design, kind))


def _last_pages(design: str) -> Iterator[tuple[Codes, Codes]]:
    """Every last page that is not full, and the same page when it is."""

    first, full = len(codes_of(design, 1)), codes_of(design, 2)
    for count in range(1, len(full)):
        yield codes_of(design, 2, first + count), full


@pytest.mark.parametrize("design", DESIGNS)
def test_a_page_that_is_not_full_has_its_squares_where_a_full_one_has_them(design: str) -> None:
    counts = []
    for codes, full in _last_pages(design):
        counts.append(len(codes))
        for width in WIDTHS:
            whole = laid_out(full, full, width)
            if whole is None:
                continue
            found = laid_out(codes, full, width)
            assert found is not None and found.side == whole.side
            for code, place in zip(codes, found.places, strict=True):
                # The one that is printed nearest to it on a full page.
                x, y = middle(code)
                nearest = min(
                    range(len(full)),
                    key=lambda at: (middle(full[at])[0] - x) ** 2 + (middle(full[at])[1] - y) ** 2,
                )
                assert place == whole.places[nearest]
    assert counts == list(range(1, len(codes_of(design, 2))))


def test_four_rows_have_room_on_seven_cells_only_right_below_the_band() -> None:
    codes = codes_of("archive", 2)
    rows = half_lines(7, A4)
    assert small_codes(codes, codes, 7, rows) is None
    found = small_codes(codes, codes, 7, rows, goes_up=True)
    assert found is not None and min(place.y for place in found.places) == 2


def test_a_letter_page_has_room_for_four_rows_from_eight_cells_on(
    subtests: pytest.Subtests,
) -> None:
    """It is lower than an A4 one. With seven cells the last row would end on its edge."""

    for design in ("archive", "ledger", "maritime"):
        with subtests.test(design=design):
            codes = codes_of(design, 2, paper="LETTER")
            assert laid_out(codes, codes, 7, LETTER) is None
            assert laid_out(codes, codes, 8, LETTER) is not None
            assert laid_out(codes, codes, 7, A4) is not None


def test_without_codes_there_is_nothing_to_lay_out() -> None:
    codes = codes_of("forge", 2)
    assert small_codes((), codes, 20, 28) is None
    assert small_codes(codes, (), 20, 28) is None
