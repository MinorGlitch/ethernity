"""Plane geometry for template shapes and turned text, in millimeters with y pointing down."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

Point = tuple[float, float]
Bounds = tuple[float, float, float, float]
# An outline starts with a point. Each later entry is the end of a straight line, or the two
# control points and the end of a cubic curve.
Outline = Sequence[Sequence[float]]


@dataclass(frozen=True)
class BoxFit:
    """Carry points drawn in one box, from its top left corner, to a box of another size."""

    scale_x: float
    scale_y: float
    offset_x: float = 0
    offset_y: float = 0

    @classmethod
    def between(
        cls, source: tuple[float, float], target: tuple[float, float], *, proportional: bool
    ) -> BoxFit:
        """Fill the target box, or keep the proportions and center the drawing in it."""

        scale_x, scale_y = target[0] / source[0], target[1] / source[1]
        if not proportional:
            return cls(scale_x, scale_y)
        scale = min(scale_x, scale_y)
        return cls(
            scale,
            scale,
            (target[0] - source[0] * scale) / 2,
            (target[1] - source[1] * scale) / 2,
        )

    def point(self, point: Point) -> Point:
        """Map one point."""

        return (
            point[0] * self.scale_x + self.offset_x,
            point[1] * self.scale_y + self.offset_y,
        )

    def points(self, values: Sequence[float]) -> tuple[float, ...]:
        """Map a flat list of x and y values."""

        pairs = zip(values[::2], values[1::2], strict=True)
        return tuple(value for pair in pairs for value in self.point(pair))


def turn_point(point: Point, angle_deg: float, pivot: Point) -> Point:
    """Turn a point clockwise on the page about a pivot."""

    angle = math.radians(angle_deg)
    x, y = point[0] - pivot[0], point[1] - pivot[1]
    return (
        pivot[0] + x * math.cos(angle) - y * math.sin(angle),
        pivot[1] + x * math.sin(angle) + y * math.cos(angle),
    )


def turned_bounds(bounds: Bounds, angle_deg: float, pivot: Point) -> Bounds:
    """Return the upright bounds of a rectangle after turning it clockwise."""

    left, top, right, bottom = bounds
    corners = ((left, top), (right, top), (right, bottom), (left, bottom))
    xs, ys = zip(*(turn_point(corner, angle_deg, pivot) for corner in corners), strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def text_matrix(angle_deg: float) -> tuple[float, float, float, float]:
    """Return the PDF text matrix, without its position, for text turned clockwise."""

    angle = math.radians(angle_deg)
    cosine, sine = math.cos(angle), math.sin(angle)
    return cosine, -sine, sine, cosine


def outline_bounds(outline: Outline) -> Bounds:
    """Return the exact bounds of an outline, with the extremes that its curves reach."""

    (left, right), (top, bottom) = (
        (min(values), max(values))
        for values in (tuple(_axis_extremes(outline, axis)) for axis in (0, 1))
    )
    return left, top, right, bottom


def _axis_extremes(outline: Outline, axis: int) -> Iterator[float]:
    position = outline[0][axis]
    yield position
    for segment in outline[1:]:
        values = segment[axis::2]
        if len(values) == 3:
            yield from _curve_turning_values(position, *values)
        position = values[-1]
        yield position


def _curve_turning_values(
    start: float, control_1: float, control_2: float, end: float
) -> Iterator[float]:
    """Yield the positions where a cubic curve changes direction along one axis."""

    # The derivative divided by three is a * t^2 + 2 * b * t + c.
    a = end - start + 3 * (control_1 - control_2)
    b = start - 2 * control_1 + control_2
    c = control_1 - start
    square = b * b - a * c
    if square <= 0:
        return
    # Adding numbers of the same sign keeps both roots exact when a is tiny next to b, as in a
    # quadratic curve written as a cubic one.
    q = -(b + math.copysign(math.sqrt(square), b))
    roots = (c / q, q / a) if a else (c / q,)
    for t in roots:
        if 0 < t < 1:
            u = 1 - t
            yield u**3 * start + 3 * u * u * t * control_1 + 3 * u * t * t * control_2 + t**3 * end


__all__ = [
    "Bounds",
    "BoxFit",
    "Outline",
    "Point",
    "outline_bounds",
    "text_matrix",
    "turn_point",
    "turned_bounds",
]
