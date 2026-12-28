"""Where the codes are on a page that is too small to show its print.

They are squares of one size in even columns and rows, as large as the paper lets them be. The page
says in which column and row each one is. Nothing here knows a design by its name.

Three columns need seven cells. Four rows then have room on A4, right below the band. A Letter page
is shorter: its last row would end on the edge of the paper, so it has squares from eight cells on.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from functools import lru_cache
from itertools import combinations
from typing import NamedTuple, TypeAlias

from textual.geometry import Region

from ethernity.app.desk.pictures import PrintedCode

Codes: TypeAlias = tuple[PrintedCode, ...]

# Places and widths that differ by less, as parts of the page, are the same.
_SAME = 0.02
# Where the first row begins: at the start of a line where that costs nothing, half a line less
# looks torn. When the codes are to go up, it is right below the band.
_TOPS, _BELOW_BAND = (4, 3), (2,)
# A code that is alone on its page and smaller than this is a dot that says nothing.
_SMALLEST_ALONE = 2


class SmallCodes(NamedTuple):
    """The places of the codes, how large most of them are, and whether as much is free on the
    left as on the right of a page that is full."""

    places: tuple[Region, ...]
    side: int
    is_centred: bool


@lru_cache(maxsize=2048)
def small_codes(
    codes: Codes, full: Codes, columns: int, rows: int, *, goes_up: bool = False
) -> SmallCodes | None:
    """Lay out the codes of a page with so many cells across and half lines down.

    ``full`` are the codes of the same page when it has all that it can have: a page with fewer has
    them in the same places. None when they would touch, or have no room at all.
    """

    if not codes or not full:
        return None
    if len(full) == 1:
        place = _alone(full[0], columns, rows)
        if place.width < _SMALLEST_ALONE or not _fit([place], columns, rows):
            return None
        return SmallCodes((place,), place.width, True)
    even = _most_of_one_size(full)
    usual, columns_at = even[0].width, _apart(code.x for code in even)
    if len(even) == len(full):
        grid = _in_rows(even, len(columns_at), columns, rows, _BELOW_BAND if goes_up else _TOPS)
    else:
        grid = _among_others(even, len(columns_at), columns, rows)
    if grid is None:
        return None
    side, lefts, tops = grid
    rows_at = _apart(code.y for code in even)
    places = tuple(
        Region(lefts[_nearest(columns_at, code.x)], tops[_nearest(rows_at, code.y)], side, side)
        if abs(code.width - usual) < _SAME
        else _alone(code, columns, rows)
        for code in codes
    )
    if not _fit(places, columns, rows):
        return None
    return SmallCodes(places, side, lefts[0] == columns - lefts[-1] - side)


class _Grid(NamedTuple):
    """How large the squares are, and where each column and each row begins."""

    side: int
    lefts: Sequence[int]
    tops: Sequence[int]


def _in_rows(
    codes: Sequence[PrintedCode], across: int, columns: int, rows: int, tops: Sequence[int]
) -> _Grid | None:
    """The largest squares with which all codes have room. None when even dots have none."""

    down = len(_apart(code.y for code in codes))
    most = _widest(codes, across, columns)

    def side_below(top: int) -> int:
        return min(most, (rows - top) // down - 1)

    top = max(tops, key=side_below)
    if (side := side_below(top)) < 1:
        return None
    # Half a line more between the rows, when the last one still has some paper below it. Then the
    # columns can have more between them too.
    is_wide = top + down * side + 2 * (down - 1) < rows
    step = side + (2 if is_wide else 1)
    return _Grid(
        side,
        _lefts(across, side, columns, 2 if is_wide else 1),
        [top + row * step for row in range(down)],
    )


def _among_others(
    codes: Sequence[PrintedCode], across: int, columns: int, rows: int
) -> _Grid | None:
    """The same beside codes of another size. Then every row is where it is printed."""

    if (side := _widest(codes, across, columns)) < 1:
        return None
    tops = [min(round(y * rows), rows - 1 - side) for y in _apart(code.y for code in codes)]
    return _Grid(side, _lefts(across, side, columns, 2), tops)


def _most_of_one_size(codes: Codes) -> list[PrintedCode]:
    alike = [[code for code in codes if abs(code.width - one.width) < _SAME] for one in codes]
    return max(alike, key=len)


def _widest(codes: Sequence[PrintedCode], across: int, columns: int) -> int:
    """How wide the squares can be. They are not much larger than they are printed."""

    printed = round(max(code.width for code in codes) * columns) + 1
    return min((columns - 1) // across - 1, printed)


def _lefts(across: int, side: int, columns: int, most_between: int) -> list[int]:
    """Where the columns begin, as far apart as they may be with a free cell at both edges."""

    between = most_between if across * (side + most_between) - most_between <= columns - 2 else 1
    used = across * (side + between) - between
    return [(columns - used) // 2 + column * (side + between) for column in range(across)]


def _alone(code: PrintedCode, columns: int, rows: int) -> Region:
    """A code where it is printed. One that is in the middle of the page is there exactly."""

    side = max(1, round(code.width * columns))
    is_in_the_middle = abs(code.x + code.width / 2 - 0.5) < _SAME
    if is_in_the_middle:
        side += (columns - side) % 2
        x = (columns - side) // 2
    else:
        x = max(1, min(round(code.x * columns), columns - 1 - side))
    y = max(min(_TOPS), min(round(code.y * rows), rows - 1 - side))
    return Region(x, y, side, side)


def _fit(places: Collection[Region], columns: int, rows: int) -> bool:
    """Whether all of them are on the paper, and no two touch."""

    page = Region(0, 0, columns, rows)
    return all(page.contains_region(place) for place in places) and not any(
        one.grow((1, 1, 1, 1)).overlaps(other) for one, other in combinations(places, 2)
    )


def _apart(places: Iterable[float]) -> list[float]:
    """The columns or rows that these places are in, in their order."""

    found: list[float] = []
    for place in sorted(places):
        if not found or place - found[-1] >= _SAME:
            found.append(place)
    return found


def _nearest(known: Sequence[float], place: float) -> int:
    return min(range(len(known)), key=lambda index: abs(known[index] - place))


__all__ = ["Codes", "SmallCodes", "small_codes"]
