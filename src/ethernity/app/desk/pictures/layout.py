"""Map printed marks and code slots onto a page measured in terminal half cells."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import pairwise
from math import ceil, floor
from typing import NamedTuple

from textual.geometry import Region

from ethernity.app.desk.printing.page_sketch import CodeSlot, Mark, MarkKind, PageSketch

# Codes are drawn larger than printed, or nothing of them could be seen: at most this much, when
# there are several on the page and when there is only one.
_LARGER, _LARGER_ALONE = 1.55, 2.2
# On a small paper all codes take more of its width than this. They come close to each other then,
# and one free dot is not seen between them, because their corners are one apart too.
_CROWDED = 0.3
# From this size on the three corners of a code stand apart.
CORNER_SIZE = 5
# Rows of codes that are closer than this have no room for the names of the codes between them.
_ROOM_FOR_NAMES = 4
# The card that a design prints behind its codes reaches this far around them at most.
_CARD_MARGIN = 2
# What is printed around one code belongs to it when it is at most this many times as large as the
# code. Printed edges that are closer than this part of a half cell are one edge.
_CARD, _SLACK = 2.6, 0.3
# A row of a list in step is at most this many half cells from its place in the list as it is
# printed. Up to four rows always are: their step is rounded by a half at most, which puts the
# first and the last three quarters out. The list as a whole then stands on the half cell above
# or below where it is printed.
_OUT_OF_STEP = 0.75
# A mark smaller than this many half cells that lies at most this far outside the card of a code
# is one of the ticks at its corners. On a large page they are larger: then both are these parts
# of the side of the code.
_TICK, _HOLD = 1.5, 0.6
_TICK_OF_CODE, _HOLD_OF_CODE = 0.12, 0.06
# Something smaller than this on one side has the size it is printed in. Larger things have their
# edges where they are printed, so that boxes which touch in print touch here too. It is also how
# thick something is from which it counts as a box, and how close "printed near a code" is.
SMALL_MARK = 3


def short_title(words: str, room: int) -> str:
    """Leave out whole words at the end until the rest fits. Empty when not even one does."""
    if len(words) > room:
        words = words.partition(" | ")[0]
    while words and len(words) > room:
        words = words.rpartition(" ")[0].rstrip(" +-/|")
    return words


def _region_of(mark: Mark, width: int, height: int) -> Region:
    """The half cells of a mark on a page of this size. Even the thinnest has one.

    Each edge is rounded by itself, so that boxes which touch in print touch here too. But a
    small one has the size it is printed in, so that the same boxes are the same everywhere.
    """
    across, down = mark.width * width, mark.height * height
    if max(across, down) < SMALL_MARK and abs(across - down) < _SLACK:
        # A small square stays one.
        across = down = (across + down) / 2
    x, wide = _cells_along(mark.x * width, across)
    y, high = _cells_along(mark.y * height, down)
    return Region(x, y, wide, high)


class PageLayout(NamedTuple):
    """All positions are relative to the upper left of one miniature page."""

    title: str
    title_area: Region
    marks: tuple[tuple[Mark, Region], ...]
    codes: tuple[Region, ...]


def printed_layout(
    page: PageSketch, size: tuple[int, int], margin: int, end: int, full: PageSketch
) -> PageLayout:
    """Lay out this page, keeping scanned codes in their places on the complete page."""

    width, height = size
    title = short_title(page.title, width - margin - 1)
    x = max(1, min(round(page.title_at[0] * width), width - len(title) - 1))
    row = max(0 if page.band is None else 2, 2 * round(page.title_at[1] * height / 2))
    title_area = Region(x, row, len(title), 2)

    around = _AroundCodes(page, size)
    if full.codes == page.codes:
        codes = _place_codes(page.codes, size, title_area, end, around)
    else:
        all_codes = _place_codes(full.codes, size, title_area, end, _AroundCodes(full, size))
        codes = all_codes.of(page.codes, full.codes)

    regions = _list_regions(page.marks, size, codes.hide)
    visible: list[tuple[Mark, Region]] = []
    for mark, region in zip(page.marks, regions, strict=True):
        placed = around.region_of(mark, codes.tiles)
        if placed is None:
            placed = around.clear_of_codes(mark, region, codes.tiles)
        placed = _clear_of_title(mark.kind, placed, title_area, mark.y < page.title_at[1])
        if placed is not None and placed.area and not codes.hide(mark.kind, placed):
            visible.append((mark, placed))
    # Paint the background of every box before its text, preserving order within each group.
    visible.sort(key=lambda pair: pair[0].kind == "words")
    return PageLayout(title, title_area, tuple(visible), codes.tiles)


def _list_regions(
    marks: Sequence[Mark], size: tuple[int, int], hidden: Callable[[MarkKind, Region], bool]
) -> list[Region]:
    """Align repeated rows and their text on the same half-cell grid.

    Try the nearest step first. Keep the original positions if alignment would hide
    a mark behind a code or make two previously separate lines collide.
    """

    width, height = size
    plain = [_region_of(mark, width, height) for mark in marks]
    lists = _lists_of(marks)
    if not lists:
        return plain
    regions = plain.copy()
    spacing = {i: mark.line * height for i, mark in enumerate(marks) if mark.kind == "words"}
    original = {i: _lines_at(plain[i], line) for i, line in spacing.items()}
    lines = original.copy()
    aligned: set[int] = set()
    fixed: set[int] = set()

    for members in lists:
        if any(index in aligned or index in fixed for index in members):
            continue
        text = {} if marks[members[0]].kind == "words" else _text_in_rows(members, marks)
        # Text in nested boxes follows the first list that claimed it.
        text = {index: row for index, row in text.items() if index not in aligned}
        if fixed.intersection(text):
            continue
        for candidate in _in_step(members, text, marks, plain, height):
            if _hides_more(candidate, marks, plain, hidden):
                continue
            changed = {
                i: _lines_at(place, spacing[i]) for i, place in candidate.items() if i in spacing
            }
            if _is_crowded(changed, lines, original):
                continue
            lines.update(changed)
            for index, region in candidate.items():
                regions[index] = region
            aligned.update(text)
            break
        else:
            fixed.update(text)
    return regions


def _hides_more(
    stepped: Mapping[int, Region],
    marks: Sequence[Mark],
    plain: Sequence[Region],
    hidden: Callable[[MarkKind, Region], bool],
) -> bool:
    """Tell whether a list in step loses something that is drawn where it is printed."""

    return any(
        hidden(marks[index].kind, place) and not hidden(marks[index].kind, plain[index])
        for index, place in stepped.items()
    )


def _lists_of(marks: Sequence[Mark]) -> list[list[int]]:
    """The marks that may be lists, each from its top down. Those of boxes come first."""

    alike: dict[tuple[MarkKind, str, float, float], list[int]] = {}
    for index, mark in enumerate(marks):
        same = (mark.kind, mark.colour, round(mark.x, 3), round(mark.height, 3))
        alike.setdefault(same, []).append(index)
    lists = [
        sorted(members, key=lambda index: marks[index].y)
        for members in alike.values()
        if len(members) > 2
    ]
    return sorted(lists, key=lambda members: marks[members[0]].kind == "words")


def _text_in_rows(members: Sequence[int], marks: Sequence[Mark]) -> dict[int, int]:
    """The text that is printed in the rows of a list: which mark it is, and the mark of its row.

    A row reaches from where it starts to where the next one starts.
    """

    tops = [marks[index].y for index in members]
    step = (tops[-1] - tops[0]) / (len(tops) - 1)
    rows: dict[int, int] = {}
    for index, mark in enumerate(marks):
        # The middle of its first line, which may start a little above the box of its row.
        middle = mark.y + (min(mark.line, mark.height) or mark.height) / 2
        place = bisect_right(tops, middle) - 1
        if mark.kind == "words" and place >= 0 and middle < tops[place] + step:
            rows[index] = members[place]
    return rows


def _in_step(
    members: Sequence[int],
    text: Mapping[int, int],
    marks: Sequence[Mark],
    plain: Sequence[Region],
    height: int,
) -> Iterator[dict[int, Region]]:
    """The ways to draw the rows of a list and the ``text`` in them in step, the nearest first.

    There is none for a list that is too long or too uneven for it.
    """

    tops = [marks[index].y * height for index in members]
    one = members[0]
    for rows in _rows_in_step(tops, marks[one].height * height, plain[one].height):
        stepped = {
            index: Region(plain[index].x, y, plain[index].width, high)
            for index, (y, high) in zip(members, rows, strict=True)
        }
        for index, row in text.items():
            # As far below the top of its row in every row. Moved by as much as its row, the two
            # roundings would add up and the lines would stand at uneven steps.
            below = _whole((marks[index].y - marks[row].y) * height)
            stepped[index] = plain[index].translate((0, stepped[row].y + below - plain[index].y))
        yield stepped


def _rows_in_step(tops: Sequence[float], high: float, plain: int) -> list[list[tuple[int, int]]]:
    """Where each row of a short list may start, and how high it is: the nearest way first.

    ``tops`` and ``high`` are where the rows are printed, in half cells. ``plain`` is how high
    one is when it is rounded by itself. Every row stays near where it is printed, so there is
    no way for a list that is too long. The others have two: the list starts on the half cell
    above where it is printed or on the one below, for when the nearer one is taken.
    """

    steps = [below - above for above, below in pairwise(tops)]
    if max(steps) - min(steps) >= _SLACK:
        return []
    printed = sum(steps) / len(steps)
    step = _whole(printed)
    if step < 2:
        return []
    if abs(high - printed) < _SLACK:
        # Rows that touch in print.
        high_here = step
    else:
        high_here = plain if high < SMALL_MARK else _whole(high)
    # The whole list is as near to where it is printed as it can be.
    firsts = [top - place * step for place, top in enumerate(tops)]
    middle = sum(firsts) / len(firsts)
    if round(max(abs(first - middle) for first in firsts), 3) > _OUT_OF_STEP:
        return []
    nearest = sorted({floor(middle), ceil(middle)}, key=lambda first: abs(first - middle))
    return [[(first + place * step, high_here) for place in range(len(tops))] for first in nearest]


def _is_crowded(
    changed: Mapping[int, list[Region]],
    lines: Mapping[int, list[Region]],
    original: Mapping[int, list[Region]],
) -> bool:
    """Only newly adjacent lines would make previously visible text disappear."""

    def touch(first: list[Region], second: list[Region]) -> bool:
        return any(_next_to(a, b) for a in first for b in second)

    return any(
        touch(proposed, changed.get(other, current)) and not touch(original[index], original[other])
        for index, proposed in changed.items()
        for other, current in lines.items()
        if index != other
    )


def _next_to(one: Region, other: Region) -> bool:
    """Tell whether no half cell is free between two things, one of them above the other."""

    return one.grow((1, 0, 1, 0)).overlaps(other)


def _lines_at(place: Region, line: float) -> list[Region]:
    return [Region(place.x, row, place.width, 1) for row in line_rows(place, line)]


def line_rows(place: Region, line: float) -> range:
    """The rows where the lines of a text are drawn, a free half cell between two of them.

    As many lines as a place of this height has in print, or as many as have room for all of
    them. More would draw one line that is printed high as two.
    """

    rows = range(place.y, place.bottom, max(2, round(line)))
    printed = round(place.height / line) if line > 0 else len(rows)
    fit = sum(row - place.y + line <= place.height for row in rows)
    return rows[: max(1, printed, fit)]


def _cells_along(start: float, size: float) -> tuple[int, int]:
    first = round(start)
    if size < SMALL_MARK:
        return first, max(1, _whole(size))
    return first, max(1, round(start + size) - first)


def _whole(size: float) -> int:
    """Rounded, and the same for sizes that only differ by how they were worked out."""
    return round(round(size, 3))


class _Box(NamedTuple):
    """Where something is printed, in half cells of the page that are not rounded."""

    left: float
    top: float
    right: float
    bottom: float

    @property
    def size(self) -> tuple[float, float]:
        return self.right - self.left, self.bottom - self.top

    def holds(self, other: _Box) -> bool:
        return (
            self.left <= other.left + _SLACK
            and self.top <= other.top + _SLACK
            and other.right <= self.right + _SLACK
            and other.bottom <= self.bottom + _SLACK
        )


def _box_around(boxes: Sequence[_Box]) -> _Box:
    return _Box(
        min(box.left for box in boxes),
        min(box.top for box in boxes),
        max(box.right for box in boxes),
        max(box.bottom for box in boxes),
    )


def _box_of(printed: Mark | CodeSlot, page: tuple[int, int]) -> _Box:
    width, height = page
    left, top = printed.x * width, printed.y * height
    return _Box(left, top, left + printed.width * width, top + printed.height * height)


class _AroundCodes:
    """Places what a design prints around one code: its frame, its card and what is on them.

    A code stands on whole half cells. Rounded by itself, a frame around it would stand loose: a
    half cell to one side at one size of the page, to the other at the next. So all of this keeps
    its distance to the edges of the code, rounded once.
    """

    def __init__(self, page: PageSketch, size: tuple[int, int]) -> None:
        self.size = size
        self.codes = [_box_of(code, size) for code in page.codes]
        marks = [_box_of(mark, size) for mark in page.marks]
        self.rooms = [self._room_of(code, marks) for code in self.codes]

    def reach(self, codes: Iterable[int]) -> tuple[int, int]:
        """How far these codes are apart at least, across and down, so that this fits between.

        ``codes`` are their places among the codes of the page.
        """

        pairs = [(self.codes[index], self.rooms[index]) for index in codes]
        across = [
            sum(_margins(code.left - room.left, room.right - code.right)) for code, room in pairs
        ]
        down = [
            sum(_margins(code.top - room.top, room.bottom - code.bottom)) for code, room in pairs
        ]
        return max(across, default=0) + 1, max(down, default=0) + 1

    def _room_of(self, code: _Box, marks: Sequence[_Box]) -> _Box:
        """What belongs to the code: the boxes around it alone that are not much larger."""

        wide, high = (side * _CARD for side in code.size)
        cards = [
            mark
            for mark in marks
            if mark.size[0] <= wide
            and mark.size[1] <= high
            and [other for other in self.codes if mark.holds(other)] == [code]
        ]
        room = _box_around([code, *cards])
        # Marks at the corners of a card may be printed a little outside it.
        side = max(code.size)
        hold, tick = max(_HOLD, side * _HOLD_OF_CODE), max(_TICK, side * _TICK_OF_CODE)
        near = _Box(room.left - hold, room.top - hold, room.right + hold, room.bottom + hold)
        ticks = [mark for mark in marks if max(mark.size) < tick and near.holds(mark)]
        return _box_around([room, *ticks]) if cards else room

    def region_of(self, mark: Mark, tiles: Sequence[Region]) -> Region | None:
        """The half cells of a mark that belongs to a code. None when it belongs to none.

        ``tiles`` are the places where the codes are drawn.
        """

        box = _box_of(mark, self.size)
        for code, tile, room in zip(self.codes, tiles, self.rooms, strict=False):
            if room.holds(box):
                across = (code.left, code.right), (tile.x, tile.right)
                down = (code.top, code.bottom), (tile.y, tile.bottom)
                x, right = _held(
                    _beside((box.left, box.right), *across),
                    _beside((room.left, room.right), *across),
                )
                y, bottom = _held(
                    _beside((box.top, box.bottom), *down),
                    _beside((room.top, room.bottom), *down),
                )
                region = Region(x, y, right - x, bottom - y)
                if _is_on_two_sides(region, tile):
                    # A frame has four sides or none: this one lies under the code.
                    return tile
                if mark.kind == "words" and _is_squeezed(box, code, region, tile):
                    # The room of the code has no half cell left between them: no text then.
                    return Region(x, y, 0, 0)
                return region
        return None

    def clear_of_codes(self, mark: Mark, region: Region, tiles: Sequence[Region]) -> Region:
        """Text that is printed clear above or below a code, and would lie against it here.

        It keeps the distance to where the code is drawn, with the frame that belongs to it.
        """

        if mark.kind != "words":
            return region
        box = _box_of(mark, self.size)
        for code, tile, room in zip(self.codes, tiles, self.rooms, strict=False):
            down = (code.top, code.bottom), (tile.y, tile.bottom)
            frame = (room.top, room.bottom), _beside((room.top, room.bottom), *down)
            # The code itself, then the frame around it.
            for printed, drawn in (down, frame):
                gap = max(printed[0] - box.bottom, box.top - printed[1])
                against = Region(tile.x, drawn[0], tile.width, drawn[1] - drawn[0])
                if 0 <= gap < SMALL_MARK and _next_to(region, against):
                    y, bottom = _beside((box.top, box.bottom), printed, drawn)
                    return Region(region.x, y, region.width, bottom - y)
        return region


def _is_on_two_sides(region: Region, tile: Region) -> bool:
    """Tell whether something around a code would reach past it on two opposite sides only.

    By one half cell, which rounding gives to one pair of its sides and not to the other.
    """

    across = (tile.x - region.x, region.right - tile.right)
    down = (tile.y - region.y, region.bottom - tile.bottom)
    return {across, down} == {(0, 0), (1, 1)}


def _is_squeezed(box: _Box, code: _Box, region: Region, tile: Region) -> bool:
    """Tell whether something printed clear above or below a code lies against it when drawn."""

    clear = _whole(max(code.top - box.bottom, box.top - code.bottom)) >= 1
    return clear and _next_to(region, tile)


def _beside(
    mark: tuple[float, float], code: tuple[float, float], tile: tuple[int, int]
) -> tuple[int, int]:
    """Where something starts and ends along one side of a code that is drawn as the tile.

    All three are a start and an end along that side. What reaches over the middle of the code
    keeps the distance of both its ends to the ends of the code. Something else keeps its size
    and the distance of its outer end. When it is printed clear of the code, it is clear of the
    tile too.
    """

    start, end = mark
    before, after = _margins(code[0] - start, end - code[1])
    first, last = tile[0] - before, tile[1] + after
    if start < sum(code) / 2 < end:
        return first, max(last, first + 1)
    size = max(1, _whole(end - start))
    if end <= sum(code) / 2:
        if _whole(code[0] - end) >= 1:
            first = min(first, tile[0] - size - 1)
        return first, first + size
    if _whole(start - code[1]) >= 1:
        last = max(last, tile[1] + size + 1)
    return last - size, last


def _margins(before: float, after: float) -> tuple[int, int]:
    """How far something reaches past the two ends of a code, in whole half cells."""

    if abs(before - after) < _SLACK:
        # As far on both sides in print, so as far on both sides here.
        before = after = (before + after) / 2
    return _whole(before), _whole(after)


def _held(span: tuple[int, int], room: tuple[int, int]) -> tuple[int, int]:
    """A start and an end, moved back into the room they belong to where they stick out."""

    start, end = span
    shift = max(room[0] - start, 0) + min(room[1] - end, 0)
    return start + shift, end + shift


def title_clearance(title: Region) -> Region:
    """The cells of a title, with the one before and the one after it."""
    return title.grow((0, 1, 0, 1))


def _clear_of_title(kind: MarkKind, region: Region, title: Region, above: bool) -> Region | None:
    """Keep the title free. None when the mark is left out for it.

    Text and small boxes that run into the title are left out. A line across it moves to the half
    cell before the title when it is printed ``above`` it, else to the one after it.
    """

    if not region.overlaps(title_clearance(title)):
        return region
    if kind == "words":
        return None
    if kind == "fill" and region.height <= 2:
        row = title.y - 1 if above else title.bottom
        is_line = region.width > title.width
        return Region(region.x, row, region.width, 1) if is_line and row >= 0 else None
    return region


class _PlacedCodes(NamedTuple):
    """Where the codes of a page are drawn.

    ``room`` is what they take together when they stand in rows and columns, with ``gap`` half
    cells between two rows. None when they don't.
    """

    tiles: tuple[Region, ...]
    room: Region | None = None
    gap: int = 0

    def of(self, some: Sequence[CodeSlot], codes: Sequence[CodeSlot]) -> _PlacedCodes:
        """The places of some of these codes only. Each is one that is printed in its place."""

        def distance(one: CodeSlot, other: CodeSlot) -> float:
            return (one.x - other.x) ** 2 + (one.y - other.y) ** 2

        nearest = [
            min(range(len(codes)), key=lambda index: distance(one, codes[index])) for one in some
        ]
        return self._replace(tiles=tuple(self.tiles[index] for index in nearest))

    def hide(self, kind: MarkKind, region: Region) -> bool:
        """Tell whether something printed among the codes would run into them at this size."""

        if self.room is None:
            return False
        if kind != "words":
            if region.height == 1 and region.width >= self.room.width:
                # A line across the page, such as the one over its foot, is no part of a code.
                # It is there while a half cell is free between it and the codes.
                return _next_to(self.room, region)
            # The card of one code, or the box of its name. It lies mostly behind the codes.
            around = self.room.grow((_CARD_MARGIN,) * 4)
            holds = sum(region.contains_region(tile) for tile in self.tiles)
            return holds <= 1 and 2 * region.intersection(around).area >= region.area
        if self.gap < _ROOM_FOR_NAMES:
            # No name fits between two rows, so the first row has none above it either. Nor does
            # the foot of the page touch the last row.
            return region.overlaps(self.room.grow((self.gap, 0, 1, 0)))
        return any(_next_to(tile, region) for tile in self.tiles)


def _place_codes(
    codes: Sequence[CodeSlot],
    page: tuple[int, int],
    title: Region,
    end: int,
    around: _AroundCodes,
) -> _PlacedCodes:
    """Place the codes of a page that is drawn as it is printed, above the half cell ``end``.

    Codes that stand in rows and columns get whole cells between them, the same everywhere, or
    rounding would make some gaps wider than others. They stay below a title that they would run
    into, and come closer to each other when the page is too short for that. Where what is
    printed ``around`` each code is drawn, they keep room for it between them.
    """

    width, height = page
    sizes = [round(code.width, 2) for code in codes]
    if len(set(sizes)) == 1 and len(codes) > 1:
        reach = around.reach(range(len(codes)))
        return _place_together(codes, page, title, end, reach, alone=True)
    # Codes of one size stand together, the others where they are printed.
    tiles: dict[int, Region] = {}
    for size in set(sizes):
        group = [index for index, other in enumerate(sizes) if other == size]
        if len(group) > 1:
            together = _place_together(
                [codes[index] for index in group], page, title, end, around.reach(group)
            )
            tiles.update(zip(group, together.tiles, strict=True))
        else:
            tiles[group[0]] = _true_place(codes[group[0]], width, height, end)
    return _PlacedCodes(tuple(tiles[index] for index in range(len(codes))))


def _place_together(
    codes: Sequence[CodeSlot],
    page: tuple[int, int],
    title: Region,
    end: int,
    reach: tuple[int, int],
    *,
    alone: bool = False,
) -> _PlacedCodes:
    """Place codes of one size, which stand in rows, in columns or in both.

    They keep ``reach`` half cells between them, for what is printed around each. ``alone`` says
    that the page has no codes of another size.
    """

    width, height = page
    # Places that differ by less than rounding are one column or row.
    lefts, tops = [round(code.x, 3) for code in codes], [round(code.y, 3) for code in codes]
    columns, rows = sorted(set(lefts)), sorted(set(tops))
    first = codes[0]
    across, down = _step(columns, width), _step(rows, height)
    # In rows and columns that have the page for themselves, the cards of the codes are left out,
    # and two free half cells are enough.
    free = (2, 2) if alone and min(len(columns), len(rows)) > 1 else reach
    side = max(2, min(round(first.width * width), across - free[0], down - free[1]))
    # The block of them keeps its middle.
    middle_x = (columns[0] + columns[-1] + first.width) / 2 * width
    middle_y = (rows[0] + rows[-1] + first.height) / 2 * height
    wide = (len(columns) - 1) * across + side
    left = round(middle_x - wide / 2)
    below_title = title.bottom if left < title.right and title.x < left + wide else 0
    if len(rows) < 2:
        # One row has no step down that could give way first.
        down = side
    while below_title + (len(rows) - 1) * down + side > end and side > 2:
        down, side = down - 1, side - (0 if down > side + 1 else 1)
    wide, high = (len(columns) - 1) * across + side, (len(rows) - 1) * down + side
    left = round(middle_x - wide / 2)
    top = max(below_title, min(round(middle_y - high / 2), end - high))
    tiles = tuple(
        Region(left + columns.index(x) * across, top + rows.index(y) * down, side, side)
        for x, y in zip(lefts, tops, strict=True)
    )
    if min(len(columns), len(rows)) < 2:
        # One row or one column of them. What is printed around each stays.
        return _PlacedCodes(tiles)
    return _PlacedCodes(tiles, Region(left, top, wide, high), down - side)


def _step(places: Sequence[float], size: int) -> int:
    """How far the codes of two columns or rows are apart: whole half cells, the same for all.

    The whole page when there is one column or row only, which then sets no limit.
    """
    if len(places) < 2:
        return size
    return max(3, round((places[-1] - places[0]) * size / (len(places) - 1)))


def _true_place(code: CodeSlot, width: int, height: int, end: int) -> Region:
    """A square around the middle of the code, of the nearest whole size to the printed one."""

    side = max(2, round(code.width * width))
    x = round((code.x + code.width / 2) * width - side / 2)
    y = round((code.y + code.height / 2) * height - side / 2)
    return Region(x, min(y, max(0, end - side)), side, side)


def simple_code_squares(
    codes: Sequence[CodeSlot], page: tuple[int, int], body: Region
) -> list[Region]:
    """Make room for the codes of a simple page: around their places, as large as they can be.

    Codes that are printed in one size are drawn in one size. On a page that is too small for all
    of them, some are left out, so that the others don't run into one block.
    """

    width, height = page
    larger = _LARGER if len(codes) > 1 else _LARGER_ALONE

    def square(code: CodeSlot, side: int) -> Region:
        middle_x, middle_y = (code.x + code.width / 2) * width, (code.y + code.height / 2) * height
        around = Region(round(middle_x - side / 2), round(middle_y - side / 2), side, side)
        return around.translate_inside(body)

    sides = dict.fromkeys((code.width for code in codes), 1)
    growing = set(sides)
    while growing:
        for printed in sorted(growing):
            tried = {**sides, printed: sides[printed] + 1}
            squares = [square(code, tried[code.width]) for code in codes]
            if tried[printed] <= printed * width * larger and _have_room(squares, body, width):
                sides = tried
            else:
                growing.remove(printed)
    drawn: list[Region] = []
    for place in _rows_in_one_step([square(code, sides[code.width]) for code in codes], body):
        if all(_are_apart(place, other, 1) for other in drawn):
            drawn.append(place)
    return drawn


def _rows_in_one_step(places: Sequence[Region], body: Region) -> list[Region]:
    """Give the codes of one size in one row one step from each to the next.

    Rounded one by one, codes that are printed as far apart each time have one half cell between
    two of them and two between the next.
    """

    rows: dict[tuple[int, int], list[int]] = {}
    for index, place in enumerate(places):
        rows.setdefault((place.y, place.width), []).append(index)
    stepped = list(places)
    for members in rows.values():
        members.sort(key=lambda index: places[index].x)
        lefts = [places[index].x for index in members]
        steps = [after - before for before, after in pairwise(lefts)]
        if len(members) < 3 or max(steps) - min(steps) != 1:
            continue
        step = round(sum(steps) / len(steps))
        first = round(sum(lefts) / len(lefts) - step * (len(lefts) - 1) / 2)
        first = max(
            body.x, min(first, body.right - step * (len(lefts) - 1) - places[members[0]].width)
        )
        for place, index in enumerate(members):
            stepped[index] = places[index].translate((first + place * step - lefts[place], 0))
    return stepped


def _are_crowded(sides: Sequence[int], page_width: int) -> bool:
    smallest = min(sides)
    return len(sides) > 1 and smallest >= CORNER_SIZE and smallest > _CROWDED * page_width


def _have_room(squares: Sequence[Region], body: Region, page_width: int) -> bool:
    gap = 2 if _are_crowded([square.width for square in squares], page_width) else 1
    apart = all(
        _are_apart(one, other, gap)
        for index, one in enumerate(squares)
        for other in squares[index + 1 :]
    )
    return apart and all(body.contains_region(square) for square in squares)


def _are_apart(one: Region, other: Region, gap: int) -> bool:
    return not one.grow((gap, gap, gap, gap)).overlaps(other)


def page_rows(columns: int, ratio: float) -> int:
    """How many half cells a paper is high. It ends with a whole line."""
    return 2 * round(columns * ratio / 2)
