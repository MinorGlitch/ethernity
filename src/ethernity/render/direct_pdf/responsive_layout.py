"""A grid of items sized from the room it is given.

The helpers in this module operate only on physical geometry. They know nothing of named paper
sizes or designs, so a grid can be measured in any room that holds one item at its smallest
size.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from ethernity.render.direct_pdf.types import PdfRect

GridDistribution = Literal["start", "center", "space_between"]

_GEOMETRY_EPSILON_MM = 0.01
_SAME_SIZE_MM = 1e-6


class NoRoomForGrid(ValueError):
    """The room of a grid does not hold one item at its smallest size."""


@dataclass(frozen=True)
class GridPolicy:
    """What a grid asks of its room: items no larger than drawn and no smaller than legible."""

    largest_item_width_mm: float
    largest_item_height_mm: float
    smallest_item_width_mm: float
    smallest_item_height_mm: float
    column_gap_mm: float = 0.0
    row_gap_mm: float = 0.0
    horizontal_distribution: GridDistribution = "start"
    vertical_distribution: GridDistribution = "start"

    def __post_init__(self) -> None:
        for field_name, value in (
            ("largest_item_width_mm", self.largest_item_width_mm),
            ("largest_item_height_mm", self.largest_item_height_mm),
            ("smallest_item_width_mm", self.smallest_item_width_mm),
            ("smallest_item_height_mm", self.smallest_item_height_mm),
        ):
            _require_finite_positive(value, field_name=field_name)
        for field_name, value in (
            ("column_gap_mm", self.column_gap_mm),
            ("row_gap_mm", self.row_gap_mm),
        ):
            _require_finite_non_negative(value, field_name=field_name)
        _validate_distribution(self.horizontal_distribution, field_name="horizontal_distribution")
        _validate_distribution(self.vertical_distribution, field_name="vertical_distribution")


@dataclass(frozen=True)
class ResolvedGrid:
    """A grid capacity and item geometry measured inside a concrete container."""

    container: PdfRect
    columns: int
    rows: int
    item_width_mm: float
    item_height_mm: float
    column_gap_mm: float
    row_gap_mm: float
    horizontal_distribution: GridDistribution
    vertical_distribution: GridDistribution

    @property
    def capacity(self) -> int:
        return self.columns * self.rows

    def item_rects(self, item_count: int, *, reserve_all_rows: bool = False) -> tuple[PdfRect, ...]:
        """Place up to ``capacity`` items in row-major order."""

        if item_count < 0:
            raise ValueError("item_count must be non-negative")
        if item_count > self.capacity:
            raise ValueError(
                f"item_count exceeds resolved grid capacity: {item_count} > {self.capacity}"
            )
        if item_count == 0:
            return ()

        rows_used = self.rows if reserve_all_rows else math.ceil(item_count / self.columns)
        content_height_mm = rows_used * self.item_height_mm + (rows_used - 1) * self.row_gap_mm
        origin_y_mm, row_gap_mm = _distributed_origin_and_gap(
            start_mm=self.container.y_mm,
            available_mm=self.container.height_mm,
            item_size_mm=self.item_height_mm,
            item_count=rows_used,
            minimum_gap_mm=self.row_gap_mm,
            distribution=self.vertical_distribution,
            reserved_content_size_mm=content_height_mm,
        )

        rects: list[PdfRect] = []
        for index in range(item_count):
            row = index // self.columns
            column = index % self.columns
            items_in_row = min(self.columns, item_count - row * self.columns)
            origin_x_mm, column_gap_mm = _distributed_origin_and_gap(
                start_mm=self.container.x_mm,
                available_mm=self.container.width_mm,
                item_size_mm=self.item_width_mm,
                item_count=items_in_row,
                minimum_gap_mm=self.column_gap_mm,
                distribution=self.horizontal_distribution,
            )
            rects.append(
                PdfRect(
                    origin_x_mm + column * (self.item_width_mm + column_gap_mm),
                    origin_y_mm + row * (self.item_height_mm + row_gap_mm),
                    self.item_width_mm,
                    self.item_height_mm,
                )
            )
        return tuple(rects)


def resolve_grid(container: PdfRect, policy: GridPolicy) -> ResolvedGrid:
    """Return the grid with the most items that ``container`` holds.

    There are as many columns and rows as fit at the smallest size of an item. An item is then
    as large as its share of the room, and never larger than its largest size. A room that
    does not hold one item at its smallest size is refused.
    """

    columns = _count(container.width_mm, policy.smallest_item_width_mm, policy.column_gap_mm)
    rows = _count(container.height_mm, policy.smallest_item_height_mm, policy.row_gap_mm)
    if columns < 1 or rows < 1:
        raise NoRoomForGrid(
            f"a room of {container.width_mm:.1f} x {container.height_mm:.1f} mm holds no item"
            f" of {policy.smallest_item_width_mm:.1f} x {policy.smallest_item_height_mm:.1f} mm"
        )
    return ResolvedGrid(
        container=container,
        columns=columns,
        rows=rows,
        item_width_mm=_item_size(
            container.width_mm,
            columns,
            policy.column_gap_mm,
            (policy.smallest_item_width_mm, policy.largest_item_width_mm),
        ),
        item_height_mm=_item_size(
            container.height_mm,
            rows,
            policy.row_gap_mm,
            (policy.smallest_item_height_mm, policy.largest_item_height_mm),
        ),
        column_gap_mm=policy.column_gap_mm,
        row_gap_mm=policy.row_gap_mm,
        horizontal_distribution=policy.horizontal_distribution,
        vertical_distribution=policy.vertical_distribution,
    )


def _count(room_mm: float, smallest_mm: float, gap_mm: float) -> int:
    """Return how many items of the smallest size, with gaps between them, a length holds."""
    if not math.isfinite(room_mm) or room_mm <= 0:
        return 0
    return int((room_mm + gap_mm + _SAME_SIZE_MM) // (smallest_mm + gap_mm))


def _item_size(room_mm: float, count: int, gap_mm: float, limits: tuple[float, float]) -> float:
    """Return the share of the room one of ``count`` items has, within its two sizes."""
    smallest_mm, largest_mm = limits
    share = (room_mm - (count - 1) * gap_mm) / count
    # A share that is one of the two sizes but for its last bits is that size.
    if share > largest_mm - _SAME_SIZE_MM:
        return largest_mm
    return max(share, smallest_mm)


def _distributed_origin_and_gap(
    *,
    start_mm: float,
    available_mm: float,
    item_size_mm: float,
    item_count: int,
    minimum_gap_mm: float,
    distribution: GridDistribution,
    reserved_content_size_mm: float | None = None,
) -> tuple[float, float]:
    if item_count <= 0:
        raise ValueError("item_count must be positive")
    minimum_content_mm = (
        item_count * item_size_mm + (item_count - 1) * minimum_gap_mm
        if reserved_content_size_mm is None
        else reserved_content_size_mm
    )
    remaining_mm = available_mm - minimum_content_mm
    if remaining_mm < -_GEOMETRY_EPSILON_MM:
        raise ValueError("resolved grid content exceeds its container")
    remaining_mm = max(0.0, remaining_mm)
    if distribution == "start":
        return start_mm, minimum_gap_mm
    if distribution == "center":
        return start_mm + remaining_mm / 2.0, minimum_gap_mm
    if item_count == 1:
        return start_mm + remaining_mm / 2.0, minimum_gap_mm
    return start_mm, minimum_gap_mm + remaining_mm / (item_count - 1)


def _validate_distribution(value: str, *, field_name: str) -> None:
    if value not in {"start", "center", "space_between"}:
        raise ValueError(f"{field_name} must be start, center, or space_between")


def _require_finite_positive(value: float, *, field_name: str) -> None:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{field_name} must be finite and positive")


def _require_finite_non_negative(value: float, *, field_name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{field_name} must be finite and non-negative")


__all__ = [
    "GridDistribution",
    "GridPolicy",
    "NoRoomForGrid",
    "ResolvedGrid",
    "resolve_grid",
]
