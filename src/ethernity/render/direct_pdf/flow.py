"""Layout that measures first and places after: stacks of children, and rows cut into pages.

All lengths are printed millimetres. A node says what size it wants at a width, and paints
inside the rectangle its parent then gives it, so a child that grows pushes the ones after it.
Children in layers lie over each other instead, each in its own place in the stack.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Generic, Literal, Protocol, TypeVar

from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.types import PdfRect

# A length, the size of the content, or the room that is left; nothing means the default
# of the stack: content along it and fill across it.
Extent = float | Literal["content", "fill"] | None
Edges = tuple[float, float, float, float]

# Sums of the same lengths in another order differ in their last bits.
_SLACK_MM = 1e-9
_NO_EDGES: Edges = (0, 0, 0, 0)


class NoRoom(ValueError):
    """A child of a stack is left without width or height."""


@dataclass(frozen=True)
class Size:
    width_mm: float
    height_mm: float


@dataclass(frozen=True)
class Sizing:
    """What a node asks of the stack that holds it; margins are top, right, bottom, left."""

    width: Extent = None
    height: Extent = None
    share: float = 1
    min_height_mm: float = 0
    margin: Edges = _NO_EDGES
    # In layers: the margin is the place of the node, and the stack does not align it.
    pinned: bool = False
    # Among rows that are cut into pages: the row never ends a page while rows follow.
    keep_with_next: bool = False


class Node(Protocol):
    """Something a stack can measure and place."""

    @property
    def key(self) -> str:
        """The component id, for errors."""

    @property
    def sizing(self) -> Sizing:
        """What the node asks of its parent."""

    def measure(self, width_mm: float | None) -> Size:
        """Return the size of the content at a width; without one, at its natural width."""

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        """Return the paint plans of the node inside its rectangle."""


@dataclass(frozen=True)
class Leaf:
    """One element that measures and plans itself."""

    key: str
    sizing: Sizing
    content: Callable[[float | None], Size]
    plan: Callable[[PdfRect], PaintPlan]

    def measure(self, width_mm: float | None) -> Size:
        return self.content(width_mm)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        return [self.plan(rect)]


@dataclass(frozen=True)
class Stack:
    """Children one after another down the page or across it, or over each other in layers.

    A child in layers fills the stack inside its margin unless it has a size of its own; such
    a child keeps its place from the corner of the stack and is at most as large as the stack.
    """

    key: str
    sizing: Sizing
    children: tuple[Node, ...]
    direction: Literal["down", "across", "layers"] = "down"
    gap_mm: float = 0
    padding: Edges = _NO_EDGES
    align: Literal["start", "center", "end"] = "start"
    justify: Literal["start", "center", "end"] = "start"
    background: Callable[[PdfRect], PaintPlan] | None = None

    def measure(self, width_mm: float | None) -> Size:
        size, _ = self._arranged(width_mm, None)
        return size

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        _, boxes = self._arranged(rect.width_mm, rect.height_mm)
        plans = [self.background(rect)] if self.background else []
        for child, (x, y, width, height) in zip(self.children, boxes, strict=True):
            if width <= 0 or height <= 0:
                raise NoRoom(f"{child.key} has no room in {self.key}")
            # Offsets are summed inside the stack; its own place is added last.
            plans.extend(child.place(PdfRect(rect.x_mm + x, rect.y_mm + y, width, height)))
        return plans

    def _arranged(
        self, width_mm: float | None, height_mm: float | None
    ) -> tuple[Size, list[tuple[float, float, float, float]]]:
        """Return the size of the content and a box for each child, from the top left corner."""
        top, right, bottom, left = self.padding
        inner_width = None if width_mm is None else width_mm - (left + right)
        across = self.direction == "across"
        sizes = self._sizes_across(inner_width) if across else self._sizes_down(inner_width)
        outer = [_outer(child, size) for child, size in zip(self.children, sizes, strict=True)]
        widest = max((size.width_mm for size in outer), default=0)
        highest = max((size.height_mm for size in outer), default=0)
        content = Size(
            self._length([size.width_mm for size in outer], left) + right
            if across
            else (left + widest) + right,
            self._length([size.height_mm for size in outer], top) + bottom
            if self.direction == "down"
            else (top + highest) + bottom,
        )
        given = Size(
            content.width_mm if width_mm is None else width_mm,
            content.height_mm if height_mm is None else height_mm,
        )
        if self.direction == "layers":
            return content, self._layers(sizes, given)
        if given.width_mm < content.width_mm - _SLACK_MM:
            raise ValueError(
                f"{self.key}: its content is {content.width_mm:.2f} mm wide"
                f" and its box {given.width_mm:.2f} mm"
            )
        if given.height_mm < content.height_mm - _SLACK_MM:
            raise ValueError(
                f"{self.key}: its content is {content.height_mm:.2f} mm high"
                f" and its box {given.height_mm:.2f} mm"
            )
        return content, self._boxes(sizes, given, content)

    def _length(self, outer: Sequence[float], start: float) -> float:
        """Return where the last child ends along the stack, counted from the padding."""
        offset = start
        for index, size in enumerate(outer):
            offset = offset + (self.gap_mm if index else 0) + size
        return offset

    def _sizes_down(self, inner_width: float | None) -> list[Size]:
        sizes = []
        for child in self.children:
            _, right, _, left = child.sizing.margin
            room = None if inner_width is None else inner_width - (left + right)
            width = child.sizing.width
            if isinstance(width, (int, float)):
                if self.direction == "down" and room is not None and width > room + _SLACK_MM:
                    raise ValueError(f"{child.key} is wider than the room in {self.key}")
            elif room is None or width == "content":
                natural = child.measure(None).width_mm
                width = natural if room is None else min(natural, room)
            else:
                width = room
            sizes.append(Size(width, content_height(child, width)))
        return sizes

    def _sizes_across(self, inner_width: float | None) -> list[Size]:
        """Give fixed and measured children their width, then share out what is left."""
        widths: list[float | None] = []
        taken = shares = 0.0
        for index, child in enumerate(self.children):
            _, right, _, left = child.sizing.margin
            width = child.sizing.width
            taken = taken + (self.gap_mm if index else 0)
            if width == "fill" and inner_width is not None:
                widths.append(None)
                shares += child.sizing.share
                taken = taken + (left + right)
                continue
            if not isinstance(width, (int, float)):
                width = child.measure(None).width_mm
            widths.append(width)
            taken = taken + ((left + width) + right)
        sizes = []
        for child, width in zip(self.children, widths, strict=True):
            if width is None:
                assert inner_width is not None
                width = (inner_width - taken) * child.sizing.share / shares
                if width <= 0:
                    raise NoRoom(f"{child.key} has no room left in {self.key}")
            sizes.append(Size(width, content_height(child, width)))
        return sizes

    def _boxes(
        self, sizes: Sequence[Size], given: Size, content: Size
    ) -> list[tuple[float, float, float, float]]:
        """Place the children inside the padding of a stack of the given size."""
        top, right, bottom, left = self.padding
        room = Size(given.width_mm - (left + right), given.height_mm - (top + bottom))
        across = self.direction == "across"
        if across:
            spare, shares = max(given.width_mm - content.width_mm, 0), 0.0
        else:
            spare = max(given.height_mm - content.height_mm, 0)
            shares = sum(child.sizing.share for child in self.children if _fills_height(child))
        offset = left if across else top
        if not shares and spare:
            offset += {"start": 0.0, "center": spare / 2, "end": spare}[self.justify]
        boxes = []
        for index, (child, size) in enumerate(zip(self.children, sizes, strict=True)):
            margin_top, margin_right, margin_bottom, margin_left = child.sizing.margin
            width, height = size.width_mm, size.height_mm
            offset = offset + (self.gap_mm if index else 0)
            if across:
                beside = room.height_mm - (margin_top + margin_bottom)
                if child.sizing.height in (None, "fill"):
                    height = beside
                x, y = offset + margin_left, (top + margin_top) + self._aligned(beside - height)
                offset = offset + ((margin_left + width) + margin_right)
            else:
                if shares and _fills_height(child):
                    height += spare * child.sizing.share / shares
                beside = room.width_mm - (margin_left + margin_right)
                x, y = (left + margin_left) + self._aligned(beside - width), offset + margin_top
                offset = offset + ((margin_top + height) + margin_bottom)
            boxes.append((x, y, width, height))
        return boxes

    def _layers(
        self, sizes: Sequence[Size], given: Size
    ) -> list[tuple[float, float, float, float]]:
        """Place each child by itself inside the padding of a stack of the given size."""
        top, right, bottom, left = self.padding
        room = Size(given.width_mm - (left + right), given.height_mm - (top + bottom))
        boxes = []
        for child, size in zip(self.children, sizes, strict=True):
            margin_top, margin_right, margin_bottom, margin_left = child.sizing.margin
            beside = room.width_mm - (margin_left + margin_right)
            below = room.height_mm - (margin_top + margin_bottom)
            width = beside if child.sizing.width in (None, "fill") else size.width_mm
            height = below if child.sizing.height in (None, "fill") else size.height_mm
            # A sized child is no larger than the stack; a negative margin lets it reach out.
            width = min(width, room.width_mm - min(0.0, margin_left) - min(0.0, margin_right))
            height = min(height, room.height_mm - min(0.0, margin_top) - min(0.0, margin_bottom))
            pinned = child.sizing.pinned
            x = (left + margin_left) + (0.0 if pinned else self._aligned(beside - width))
            y = (top + margin_top) + (0.0 if pinned else _spare(below - height, self.justify))
            boxes.append((x, y, width, height))
        return boxes

    def _aligned(self, spare: float) -> float:
        return _spare(spare, self.align)

    def room(self, key: str, size: Size) -> Size | None:
        """Return the most room a stack of this size can give the node with the key.

        The node may lie inside a stack that is a child. The children beside it take what
        their content needs and no more; nothing is returned for a key the stack does not hold.
        """
        for index, child in enumerate(self.children):
            if child.key == key:
                return self._room_of(index, size)
            if isinstance(child, Stack) and child.holds(key):
                return child.room(key, self._room_of(index, size))
        return None

    def leaves(self, rect: PdfRect) -> Iterator[tuple[Node, PdfRect]]:
        """Yield each node inside the stack that is not a stack, with the rectangle it gets."""
        _, boxes = self._arranged(rect.width_mm, rect.height_mm)
        for child, (x, y, width, height) in zip(self.children, boxes, strict=True):
            place = PdfRect(rect.x_mm + x, rect.y_mm + y, width, height)
            if isinstance(child, Stack):
                yield from child.leaves(place)
            else:
                yield child, place

    def holds(self, key: str) -> bool:
        return any(
            child.key == key or (isinstance(child, Stack) and child.holds(key))
            for child in self.children
        )

    def _room_of(self, index: int, size: Size) -> Size:
        """Return the room for one child when the others have what their content needs."""
        top, right, bottom, left = self.padding
        inner = Size(size.width_mm - (left + right), size.height_mm - (top + bottom))
        child = self.children[index]
        margin_top, margin_right, margin_bottom, margin_left = child.sizing.margin
        if self.direction == "across":
            width = self._sizes_across(inner.width_mm)[index].width_mm
        else:
            width = inner.width_mm - (margin_left + margin_right)
            if isinstance(child.sizing.width, (int, float)):
                width = min(width, child.sizing.width)
        height = inner.height_mm - (margin_top + margin_bottom)
        if self.direction == "down":
            others = replace(self, children=self.children[:index] + self.children[index + 1 :])
            beside = others.measure(size.width_mm).height_mm - (top + bottom)
            height = height - beside - (self.gap_mm if len(self.children) > 1 else 0)
        elif isinstance(child.sizing.height, (int, float)):
            height = min(height, child.sizing.height)
        return Size(width, height)


def _spare(spare: float, place: str) -> float:
    if spare <= 0 or place == "start":
        return 0.0
    return spare / 2 if place == "center" else spare


def _outer(child: Node, size: Size) -> Size:
    top, right, bottom, left = child.sizing.margin
    return Size((left + size.width_mm) + right, (top + size.height_mm) + bottom)


def _fills_height(child: Node) -> bool:
    return child.sizing.height == "fill"


def content_height(child: Node, width_mm: float) -> float:
    """Return the height a stack gives a child of this width before any room is shared out."""
    height = child.sizing.height
    if isinstance(height, (int, float)):
        return height
    return max(child.sizing.min_height_mm, child.measure(width_mm).height_mm)


Row = TypeVar("Row", bound=Node)
Row_co = TypeVar("Row_co", bound=Node, covariant=True)


class RowSource(Protocol[Row_co]):
    """Rows that are made one at a time, each for the page that takes it."""

    @property
    def done(self) -> bool:
        """Whether every row is taken."""

    def peek(self, page: int, position: int) -> Row_co | None:
        """Return the next row as this page prints it below ``position`` rows.

        Nothing comes back when the page takes no more rows, or after the last row.
        """

    def advance(self) -> None:
        """Take the row that was last returned."""

    def mark(self) -> object:
        """Return the place before the next row."""

    def rewind(self, mark: object) -> None:
        """Go back to a place, so that the rows after it are made again."""


@dataclass
class ListRows(Generic[Row]):
    """Rows that are known before the pages are: one maker for each.

    A maker is called with the page that tries the row and the number of rows above it.
    """

    makers: Sequence[Callable[[int, int], Row]]
    position: int = 0

    @property
    def done(self) -> bool:
        return self.position >= len(self.makers)

    def peek(self, page: int, position: int) -> Row | None:
        return None if self.done else self.makers[self.position](page, position)

    def advance(self) -> None:
        self.position += 1

    def mark(self) -> object:
        return self.position

    def rewind(self, mark: object) -> None:
        assert isinstance(mark, int)
        self.position = mark


def break_rows(source: RowSource[Row], room: Callable[[int], Size], key: str) -> list[list[Row]]:
    """Cut rows into pages, counted from zero.

    A row is never split, and a row that keeps with the next one never ends a page while
    rows follow. A page that takes no row is an error: no page is empty and nothing is
    dropped.
    """
    pages: list[list[Row]] = []
    while not source.done:
        page = len(pages)
        taken = _rows_that_fit(source, page, room(page))
        kept = None
        while taken and taken[-1][1].sizing.keep_with_next and not source.done:
            mark, kept = taken.pop()
            source.rewind(mark)
        if not taken:
            if kept is not None:
                raise ValueError(
                    f"{key}: page {page + 1} cannot keep {kept.key} with the row after it"
                )
            row = source.peek(page, 0)
            name = "a row" if row is None else row.key
            raise ValueError(f"{key}: page {page + 1} has no room for {name}")
        pages.append([row for _, row in taken])
    return pages


def _rows_that_fit(source: RowSource[Row], page: int, space: Size) -> list[tuple[object, Row]]:
    """Take rows until the next one does not fit, with the place each one started at."""
    used = 0.0
    taken: list[tuple[object, Row]] = []
    while (row := source.peek(page, len(taken))) is not None:
        needed = row_height(row, space.width_mm)
        if used + needed > space.height_mm + _SLACK_MM:
            break
        taken.append((source.mark(), row))
        source.advance()
        used += needed
    return taken


def spare_rows(rows: Sequence[Node], room: Size, height_mm: float) -> int:
    """Return how many more rows of this height the room has under the rows it holds."""
    used = 0.0
    for row in rows:
        used += row_height(row, room.width_mm)
    return max(0, math.floor((room.height_mm - used + _SLACK_MM) / height_mm))


def row_height(row: Node, width_mm: float) -> float:
    """Return the room a row takes down its stack at a width, with its margin."""
    top, right, bottom, left = row.sizing.margin
    return (top + content_height(row, width_mm - (left + right))) + bottom


def in_columns(rows: Sequence[Node], count: int, room: Size, balanced: bool) -> list[list[Node]]:
    """Fill columns of this room from the first to the last; nothing comes back if they are full.

    Each column is filled before the next one starts. Balanced columns have the same number
    of rows instead, as few as take every row.
    """
    limit = math.ceil(len(rows) / count) if balanced else len(rows)
    columns: list[list[Node]] = [[]]
    used = 0.0
    for row in rows:
        needed = row_height(row, room.width_mm)
        if columns[-1] and (
            len(columns[-1]) == limit or used + needed > room.height_mm + _SLACK_MM
        ):
            columns.append([])
            used = 0.0
        if used + needed > room.height_mm + _SLACK_MM or len(columns) > count:
            return []
        columns[-1].append(row)
        used += needed
    return columns


__all__ = [
    "Edges",
    "Extent",
    "Leaf",
    "ListRows",
    "NoRoom",
    "Node",
    "RowSource",
    "Size",
    "Sizing",
    "Stack",
    "break_rows",
    "content_height",
    "in_columns",
    "row_height",
    "spare_rows",
]
