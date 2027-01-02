"""Text that is not upright: turned boxes, lines on an arc, and the ink of their glyphs."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace

from ethernity.render.direct_pdf.components import (
    PlacedText,
    PlacedTextPlan,
    TextAlign,
    TextPlacement,
    TextPlan,
    component_text_fit_error,
)
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitError, TextFitPolicy, shrink_sizes
from ethernity.render.direct_pdf.types import PdfRect, TextStyle
from ethernity.render.geometry import Bounds, Point, turn_point, turned_bounds
from ethernity.render.template import TextArc
from ethernity.render.types import POINT_TO_MM

# Letters on a tighter curve fan out too far to be read as a word.
_MINIMUM_RADIUS_IN_CAPITALS = 2
_BOX_TOLERANCE_MM = 0.01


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


@dataclass(frozen=True)
class _ArcLine:
    """One line measured along a circle, in one size."""

    style: TextStyle
    widths_mm: tuple[float, ...]
    spacing_mm: float
    radius_mm: float

    @property
    def length_mm(self) -> float:
        """Return the length of the line without the space after its last glyph."""

        return sum(self.widths_mm) + self.spacing_mm * (len(self.widths_mm) - 1)


@dataclass(frozen=True)
class ArcText:
    """One line of text whose glyphs stand on a circle, given in page coordinates."""

    component_id: str
    text: str
    style: TextStyle
    arc: TextArc
    shrink: bool = False
    min_size_pt: float = 6.0
    align: TextAlign = TextAlign.LEFT

    def plan(self, surface: PdfSurface, rect: PdfRect) -> PlacedTextPlan:
        """Place every glyph, and require the ink of all of them to stay in the rectangle."""

        try:
            pieces, regions = self._fitted(surface, rect)
        except TextFitError as exc:
            raise component_text_fit_error(self.component_id, exc) from exc
        layout = TextPlacement(
            component_id=self.component_id,
            rect=rect,
            used_rect=_union(regions) if regions else PdfRect(rect.x_mm, rect.y_mm, 0, 0),
            policy=TextFitPolicy.SHRINK if self.shrink else TextFitPolicy.FAIL,
            line_count=1,
            overflow_line_count=0,
            font_size_pt=pieces[0].style.size_pt if pieces else self.style.size_pt,
            overflow=False,
            ink_regions=regions,
        )
        return PlacedTextPlan(self.component_id, pieces, layout)

    def _fitted(
        self, surface: PdfSurface, rect: PdfRect
    ) -> tuple[tuple[PlacedText, ...], tuple[PdfRect, ...]]:
        if self.text.splitlines() not in ([], [self.text]):
            raise TextFitError("text on an arc has a line break", {})
        if not self.shrink:
            return self._placed(surface, rect, self.style)
        if self.min_size_pt > self.style.size_pt:
            raise ValueError(
                f"{self.component_id}: min_size_pt cannot exceed the starting text size"
            )
        for size in shrink_sizes(self.style.size_pt, self.min_size_pt):
            try:
                return self._placed(surface, rect, replace(self.style, size_pt=size))
            except TextFitError:
                continue
        raise TextFitError(
            "text cannot shrink enough to fit",
            {"size_pt": self.style.size_pt, "min_size_pt": self.min_size_pt},
        )

    def _placed(
        self, surface: PdfSurface, rect: PdfRect, style: TextStyle
    ) -> tuple[tuple[PlacedText, ...], tuple[PdfRect, ...]]:
        pieces = self._pieces(self._measured(surface, style))
        regions = glyph_regions(surface, pieces)
        if regions and not rect.contains(_union(regions), tolerance_mm=_BOX_TOLERANCE_MM):
            used = _union(regions)
            raise TextFitError(
                "text on an arc leaves its box",
                {
                    "text_mm": (used.x_mm, used.y_mm, used.right_mm, used.bottom_mm),
                    "box_mm": (rect.x_mm, rect.y_mm, rect.right_mm, rect.bottom_mm),
                },
            )
        return pieces, regions

    def _measured(self, surface: PdfSurface, style: TextStyle) -> _ArcLine:
        """Measure the line on the circle of its baseline, which may lie beside the given one."""

        spacing = style.char_spacing_pt * POINT_TO_MM
        capital = surface.glyph_ink("H", style)
        if capital is None:
            raise TextFitError("font has no capital letters for an arc", {"family": style.family})
        capital_height = -capital[1]
        # Letters rise from their baseline: away from the center when read clockwise.
        clockwise = self.arc.direction == "clockwise"
        outside = self.arc.side == "outside"
        radius = self.arc.radius
        if clockwise != outside:
            radius += capital_height if outside else -capital_height
        if radius < _MINIMUM_RADIUS_IN_CAPITALS * capital_height:
            raise TextFitError(
                "arc is too small for its text size",
                {"baseline_radius_mm": radius, "capital_height_mm": capital_height},
            )
        widths = (surface.measure_text_width(character, style) for character in self.text)
        line = _ArcLine(style, tuple(width - spacing for width in widths), spacing, radius)
        sweep = math.degrees(line.length_mm / radius)
        if self.text and sweep > self.arc.sweep + 1e-9:
            raise TextFitError(
                "text is longer than its arc", {"text_deg": sweep, "sweep_deg": self.arc.sweep}
            )
        return line

    def _pieces(self, line: _ArcLine) -> tuple[PlacedText, ...]:
        turn = 1 if self.arc.direction == "clockwise" else -1
        shares = {TextAlign.LEFT: 0.0, TextAlign.CENTER: 0.5, TextAlign.RIGHT: 1.0}
        position = -line.length_mm * shares[self.align]
        center = self.arc.center
        pieces = []
        for character, width in zip(self.text, line.widths_mm, strict=True):
            # Each glyph touches the circle with the middle of its baseline.
            bearing = self.arc.at + turn * math.degrees((position + width / 2) / line.radius_mm)
            middle = turn_point((center[0] + line.radius_mm, center[1]), bearing, center)
            angle = bearing + 90 * turn
            x, baseline = turn_point((middle[0] - width / 2, middle[1]), angle, middle)
            pieces.append(PlacedText(character, x, baseline, width, line.style, angle))
            position += width + line.spacing_mm
        return tuple(pieces)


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


def _union(rects: tuple[PdfRect, ...]) -> PdfRect:
    left = min(rect.x_mm for rect in rects)
    top = min(rect.y_mm for rect in rects)
    right = max(rect.right_mm for rect in rects)
    bottom = max(rect.bottom_mm for rect in rects)
    return _rect((left, top, right, bottom))


def _rect(bounds: Bounds) -> PdfRect:
    left, top, right, bottom = bounds
    return PdfRect(left, top, right - left, bottom - top)


__all__ = ["ArcText", "glyph_regions", "turned_text"]
