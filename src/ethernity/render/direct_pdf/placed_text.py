"""Text that is not upright: turned boxes, and the ink that their glyphs put on the page."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace

from ethernity.render.direct_pdf.components import PlacedText, PlacedTextPlan, TextPlan
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.types import PdfRect
from ethernity.render.geometry import Bounds, Point, turn_point, turned_bounds


def turned_text(
    surface: PdfSurface, plan: TextPlan, *, angle_deg: float, pivot: Point
) -> PlacedTextPlan:
    """Turn measured upright text clockwise about a point on the page."""

    pieces = []
    for piece in plan.placed_text:
        x, baseline = turn_point((piece.x_mm, piece.baseline_y_mm), angle_deg, pivot)
        pieces.append(replace(piece, x_mm=x, baseline_y_mm=baseline, angle_deg=angle_deg))
    layout = replace(
        plan.layout,
        rect=_turned_rect(plan.layout.rect, angle_deg, pivot),
        used_rect=_turned_rect(plan.layout.used_rect, angle_deg, pivot),
        ink_regions=glyph_regions(surface, pieces),
    )
    return PlacedTextPlan(plan.component_id, tuple(pieces), layout, plan.text_metadata)


def glyph_regions(surface: PdfSurface, pieces: Iterable[PlacedText]) -> tuple[PdfRect, ...]:
    """Return the upright bounds of each printed glyph.

    One rectangle around turned text would also hold much of the free page around it.
    """

    return tuple(region for piece in pieces for region in _piece_regions(surface, piece))


def _piece_regions(surface: PdfSurface, piece: PlacedText) -> Iterator[PdfRect]:
    origin = (piece.x_mm, piece.baseline_y_mm)
    x = piece.x_mm
    for character in piece.text:
        ink = surface.glyph_ink(character, piece.style)
        if ink is not None:
            left, top, right, bottom = ink
            upright = (x + left, origin[1] + top, x + right, origin[1] + bottom)
            yield _rect(turned_bounds(upright, piece.angle_deg, origin))
        x += surface.measure_text_width(character, piece.style)


def _turned_rect(rect: PdfRect, angle_deg: float, pivot: Point) -> PdfRect:
    bounds = (rect.x_mm, rect.y_mm, rect.right_mm, rect.bottom_mm)
    return _rect(turned_bounds(bounds, angle_deg, pivot))


def _rect(bounds: Bounds) -> PdfRect:
    left, top, right, bottom = bounds
    return PdfRect(left, top, right - left, bottom - top)


__all__ = ["glyph_regions", "turned_text"]
