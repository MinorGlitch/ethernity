"""Measured direct-PDF layout components."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import (
    TextFitError,
    TextFitPolicy,
    TextFitResult,
    fit_text_to_width,
)
from ethernity.render.direct_pdf.types import PdfColor, PdfRect, TextStyle
from ethernity.render.geometry import Outline, outline_bounds
from ethernity.render.types import RenderTextMetadata

MINIMUM_TEXT_SIZE_PT = 6.0


class TextAlign(StrEnum):
    """Horizontal text alignment inside a measured text box."""

    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"

    def __str__(self) -> str:
        return f"{type(self).__name__}.{self.name}"


@dataclass(frozen=True)
class BoxPlacement:
    """Geometry layout for a non-text component."""

    component_id: str
    component_type: str
    rect: PdfRect
    overflow: bool = False


@dataclass(frozen=True)
class PanelPlan:
    """Measured plan for a rectangular panel."""

    component_id: str
    rect: PdfRect
    stroke: PdfColor | None
    fill: PdfColor | None
    line_width_mm: float
    corner_radius_mm: float
    layout: BoxPlacement

    def paint(self, surface: PdfSurface) -> None:
        """Paint the planned panel."""

        if self.corner_radius_mm > 0:
            surface.draw_rounded_rect(
                self.rect,
                corner_radius_mm=self.corner_radius_mm,
                stroke=self.stroke,
                fill=self.fill,
                line_width_mm=self.line_width_mm,
            )
            return
        surface.draw_rect(
            self.rect,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
        )


@dataclass(frozen=True)
class Panel:
    """A stroked and/or filled rectangle."""

    component_id: str
    stroke: PdfColor | None = None
    fill: PdfColor | None = None
    line_width_mm: float = 0.2
    corner_radius_mm: float = 0.0

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if self.stroke is None and self.fill is None:
            raise ValueError("stroke or fill is required")
        if self.line_width_mm <= 0:
            raise ValueError("line_width_mm must be positive")
        if self.corner_radius_mm < 0:
            raise ValueError("corner_radius_mm must be non-negative")

    def plan(self, surface: PdfSurface, rect: PdfRect) -> PanelPlan:
        """Validate panel geometry before painting."""

        _ = surface
        _require_positive_rect(rect, component_id=self.component_id)
        if self.corner_radius_mm > min(rect.width_mm, rect.height_mm) / 2.0:
            raise ValueError(f"{self.component_id} corner radius is too large")
        return PanelPlan(
            component_id=self.component_id,
            rect=rect,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
            corner_radius_mm=self.corner_radius_mm,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="panel",
                rect=rect,
            ),
        )


@dataclass(frozen=True)
class EllipsePlan:
    """Measured plan for an elliptical panel."""

    component_id: str
    rect: PdfRect
    stroke: PdfColor | None
    fill: PdfColor | None
    line_width_mm: float
    layout: BoxPlacement

    def paint(self, surface: PdfSurface) -> None:
        """Paint the planned ellipse."""

        surface.draw_ellipse(
            self.rect,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
        )


@dataclass(frozen=True)
class Ellipse:
    """A stroked and/or filled ellipse."""

    component_id: str
    stroke: PdfColor | None = None
    fill: PdfColor | None = None
    line_width_mm: float = 0.2

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if self.stroke is None and self.fill is None:
            raise ValueError("stroke or fill is required")
        if self.line_width_mm <= 0:
            raise ValueError("line_width_mm must be positive")

    def plan(self, surface: PdfSurface, rect: PdfRect) -> EllipsePlan:
        """Validate ellipse geometry before painting."""

        _ = surface
        _require_positive_rect(rect, component_id=self.component_id)
        return EllipsePlan(
            component_id=self.component_id,
            rect=rect,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="ellipse",
                rect=rect,
            ),
        )


@dataclass(frozen=True)
class VectorPathPlan:
    """Measured plan for a drawing made of outlines."""

    component_id: str
    outlines: tuple[Outline, ...]
    closed: bool
    stroke: PdfColor | None
    fill: PdfColor | None
    line_width_mm: float
    layout: BoxPlacement

    def paint(self, surface: PdfSurface) -> None:
        """Paint all outlines as one shape."""

        surface.draw_path(
            self.outlines,
            closed=self.closed,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
        )


@dataclass(frozen=True)
class VectorPath:
    """A stroked and/or filled drawing of straight lines and curves."""

    component_id: str
    closed: bool = True
    stroke: PdfColor | None = None
    fill: PdfColor | None = None
    line_width_mm: float = 0.2

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if self.stroke is None and self.fill is None:
            raise ValueError("stroke or fill is required")
        if self.line_width_mm <= 0:
            raise ValueError("line_width_mm must be positive")

    def plan(self, surface: PdfSurface, outlines: Sequence[Outline]) -> VectorPathPlan:
        """Measure outlines given in page coordinates, with the ink of their line."""

        _ = surface
        lefts, tops, rights, bottoms = zip(*map(outline_bounds, outlines), strict=True)
        reach = self.line_width_mm / 2 if self.stroke is not None else 0
        left, top = min(lefts) - reach, min(tops) - reach
        rect = PdfRect(left, top, max(rights) + reach - left, max(bottoms) + reach - top)
        return VectorPathPlan(
            component_id=self.component_id,
            outlines=tuple(outlines),
            closed=self.closed,
            stroke=self.stroke,
            fill=self.fill,
            line_width_mm=self.line_width_mm,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="path",
                rect=rect,
            ),
        )


@dataclass(frozen=True)
class RulePlan:
    """Measured plan for a filled rule."""

    component_id: str
    rect: PdfRect
    color: PdfColor
    layout: BoxPlacement

    def paint(self, surface: PdfSurface) -> None:
        """Paint the planned rule."""

        surface.draw_rect(self.rect, fill=self.color)


@dataclass(frozen=True)
class Rule:
    """A thin filled rectangle used for dividers and page rules."""

    component_id: str
    color: PdfColor

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)

    def plan(self, surface: PdfSurface, rect: PdfRect) -> RulePlan:
        """Validate rule geometry before painting."""

        _ = surface
        _require_positive_rect(rect, component_id=self.component_id)
        return RulePlan(
            component_id=self.component_id,
            rect=rect,
            color=self.color,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="rule",
                rect=rect,
            ),
        )


@dataclass(frozen=True)
class LinePlan:
    """Measured plan for a straight line segment."""

    component_id: str
    start_x_mm: float
    start_y_mm: float
    end_x_mm: float
    end_y_mm: float
    color: PdfColor
    line_width_mm: float
    layout: BoxPlacement

    def paint(self, surface: PdfSurface) -> None:
        """Paint the planned line segment."""

        surface.draw_line(
            self.start_x_mm,
            self.start_y_mm,
            self.end_x_mm,
            self.end_y_mm,
            color=self.color,
            line_width_mm=self.line_width_mm,
        )


@dataclass(frozen=True)
class Line:
    """A straight line segment with bounded geometry layout."""

    component_id: str
    color: PdfColor
    line_width_mm: float = 0.2

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if self.line_width_mm <= 0:
            raise ValueError("line_width_mm must be positive")

    def plan(
        self,
        surface: PdfSurface,
        *,
        start_x_mm: float,
        start_y_mm: float,
        end_x_mm: float,
        end_y_mm: float,
    ) -> LinePlan:
        """Validate line geometry before painting."""

        _ = surface
        if start_x_mm == end_x_mm and start_y_mm == end_y_mm:
            raise ValueError(f"{self.component_id} line must have non-zero length")
        rect = _line_bounds(start_x_mm, start_y_mm, end_x_mm, end_y_mm, self.line_width_mm)
        return LinePlan(
            component_id=self.component_id,
            start_x_mm=start_x_mm,
            start_y_mm=start_y_mm,
            end_x_mm=end_x_mm,
            end_y_mm=end_y_mm,
            color=self.color,
            line_width_mm=self.line_width_mm,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="line",
                rect=rect,
            ),
        )


@dataclass(frozen=True)
class ImageBoxPlan:
    """Measured plan for an image box.

    ``code`` is which QR code of its document the image is, counted from zero.
    """

    component_id: str
    rect: PdfRect
    image: bytes
    layout: BoxPlacement
    code: int | None = None

    def paint(self, surface: PdfSurface) -> None:
        """Paint the planned image."""

        surface.draw_image_bytes(self.image, self.rect)


@dataclass(frozen=True)
class ImageBox:
    """An image constrained to a measured rectangle."""

    component_id: str
    image: bytes
    code: int | None = None

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if not self.image:
            raise ValueError("image must be non-empty")

    def plan(self, surface: PdfSurface, rect: PdfRect) -> ImageBoxPlan:
        """Validate image geometry before painting."""

        _ = surface
        _require_positive_rect(rect, component_id=self.component_id)
        return ImageBoxPlan(
            component_id=self.component_id,
            rect=rect,
            image=self.image,
            layout=BoxPlacement(
                component_id=self.component_id,
                component_type="image",
                rect=rect,
            ),
            code=self.code,
        )


@dataclass(frozen=True)
class TextLinePlacement:
    """A measured text line and the PDF baseline where it will be drawn."""

    text: str
    x_mm: float
    baseline_y_mm: float
    width_mm: float


@dataclass(frozen=True)
class PlacedText:
    """One printed piece of text: where its baseline starts, and the style it has there."""

    text: str
    x_mm: float
    baseline_y_mm: float
    width_mm: float
    style: TextStyle
    angle_deg: float = 0


@dataclass(frozen=True)
class TextPlacement:
    """Geometry and fit layout for a planned text box.

    Text that is not upright has ``ink_regions``, the bounds of its single glyphs.
    """

    component_id: str
    rect: PdfRect
    used_rect: PdfRect
    policy: TextFitPolicy
    line_count: int
    overflow_line_count: int
    font_size_pt: float
    overflow: bool
    component_type: str = "text"
    ink_regions: tuple[PdfRect, ...] | None = None


@dataclass(frozen=True)
class TextBoxPlan:
    """Measured plan for a text box."""

    component_id: str
    rect: PdfRect
    fit: TextFitResult
    lines: tuple[TextLinePlacement, ...]
    layout: TextPlacement
    text_metadata: RenderTextMetadata | None = None

    @property
    def placed_text(self) -> tuple[PlacedText, ...]:
        """Return one piece for each line, in paint order."""

        return _placed_lines(self.lines, self.fit.style)

    def paint(self, surface: PdfSurface) -> None:
        """Paint planned lines to a PDF surface."""

        _paint_text(surface, self.placed_text, self.text_metadata)


@dataclass(frozen=True)
class PlacedTextPlan:
    """Measured plan for text whose pieces have a place and a style of their own."""

    component_id: str
    placed_text: tuple[PlacedText, ...]
    layout: TextPlacement
    text_metadata: RenderTextMetadata | None = None

    def paint(self, surface: PdfSurface) -> None:
        """Paint the pieces in reading order."""

        _paint_text(surface, self.placed_text, self.text_metadata)


TextPlan = TextBoxPlan | PlacedTextPlan


def _paint_text(
    surface: PdfSurface, pieces: Sequence[PlacedText], metadata: RenderTextMetadata | None
) -> None:
    if metadata is not None:
        surface.begin_text_metadata(metadata)
    try:
        for piece in pieces:
            if piece.angle_deg:
                surface.draw_turned_text(
                    piece.x_mm, piece.baseline_y_mm, piece.text, piece.style, piece.angle_deg
                )
            else:
                surface.draw_text(piece.x_mm, piece.baseline_y_mm, piece.text, piece.style)
    finally:
        if metadata is not None:
            surface.end_text_metadata()


@dataclass(frozen=True)
class TextBox:
    """A measured text component with explicit overflow behavior."""

    component_id: str
    text: str
    style: TextStyle
    policy: TextFitPolicy = TextFitPolicy.WRAP
    align: TextAlign = TextAlign.LEFT
    min_size_pt: float | None = None
    line_height_multiplier: float = 1.2
    text_metadata: RenderTextMetadata | None = None
    max_lines: int | None = None

    def __post_init__(self) -> None:
        _validate_component_id(self.component_id)
        if self.line_height_multiplier <= 0:
            raise ValueError("line_height_multiplier must be positive")
        if self.style.size_pt < MINIMUM_TEXT_SIZE_PT:
            raise ValueError(
                f"style size must be at least {MINIMUM_TEXT_SIZE_PT:.1f} points: "
                f"{self.component_id} uses {self.style.size_pt:.2f} points"
            )
        if self.min_size_pt is not None and self.min_size_pt < MINIMUM_TEXT_SIZE_PT:
            raise ValueError(
                f"minimum size must be at least {MINIMUM_TEXT_SIZE_PT:.1f} points: "
                f"{self.component_id} uses {self.min_size_pt:.2f} points"
            )

    def plan(self, surface: PdfSurface, rect: PdfRect) -> TextBoxPlan:
        """Measure text into the provided rectangle before painting."""

        if rect.width_mm <= 0:
            raise ValueError("text box width must be positive")
        if rect.height_mm <= 0:
            raise ValueError("text box height must be positive")

        try:
            fit = fit_text_to_width(
                surface,
                self.text,
                self.style,
                max_width_mm=rect.width_mm,
                max_height_mm=rect.height_mm,
                max_lines=self.max_lines,
                policy=self.policy,
                min_size_pt=(
                    self.min_size_pt if self.min_size_pt is not None else MINIMUM_TEXT_SIZE_PT
                ),
                line_height_multiplier=self.line_height_multiplier,
            )
        except TextFitError as exc:
            raise component_text_fit_error(self.component_id, exc) from exc
        if fit.height_mm > rect.height_mm + 1e-9:
            raise TextFitError(
                "text height exceeds box height",
                {
                    "component_id": self.component_id,
                    "height_mm": fit.height_mm,
                    "box_height_mm": rect.height_mm,
                },
            )
        if fit.style.size_pt < MINIMUM_TEXT_SIZE_PT:
            raise TextFitError(
                "planned text is below the minimum readable size",
                {
                    "component_id": self.component_id,
                    "font_size_pt": fit.style.size_pt,
                    "minimum_font_size_pt": MINIMUM_TEXT_SIZE_PT,
                },
            )

        lines = _place_lines(surface, rect, fit, align=self.align)
        layout = TextPlacement(
            component_id=self.component_id,
            rect=rect,
            used_rect=used_text_rect(surface, rect, _placed_lines(lines, fit.style)),
            policy=fit.policy,
            line_count=len(fit.lines),
            overflow_line_count=len(fit.overflow_lines),
            font_size_pt=fit.style.size_pt,
            overflow=fit.split,
        )
        return TextBoxPlan(
            component_id=self.component_id,
            rect=rect,
            fit=fit,
            lines=lines,
            layout=layout,
            text_metadata=self.text_metadata,
        )


def used_text_rect(surface: PdfSurface, rect: PdfRect, pieces: Sequence[PlacedText]) -> PdfRect:
    """Return the bounds of printed pieces; without any, an empty one at the start of the box."""

    left_mm = min((piece.x_mm for piece in pieces), default=rect.x_mm)
    right_mm = max((piece.x_mm + piece.width_mm for piece in pieces), default=left_mm)
    ink_metrics = [surface.text_ink_metrics(piece.text, piece.style) for piece in pieces]
    top_mm = min(
        (
            piece.baseline_y_mm - metrics.ascent_mm
            for piece, metrics in zip(pieces, ink_metrics, strict=True)
        ),
        default=rect.y_mm,
    )
    bottom_mm = max(
        (
            piece.baseline_y_mm + metrics.descent_mm
            for piece, metrics in zip(pieces, ink_metrics, strict=True)
        ),
        default=top_mm,
    )
    return PdfRect(left_mm, top_mm, right_mm - left_mm, bottom_mm - top_mm)


def _placed_lines(lines: Sequence[TextLinePlacement], style: TextStyle) -> tuple[PlacedText, ...]:
    return tuple(
        PlacedText(line.text, line.x_mm, line.baseline_y_mm, line.width_mm, style) for line in lines
    )


def component_text_fit_error(component_id: str, exc: TextFitError) -> TextFitError:
    """Return the same error with the component that it belongs to."""

    message = str(exc)
    details: dict[str, object] = {}
    if len(exc.args) >= 1:
        message = str(exc.args[0])
    if len(exc.args) >= 2 and isinstance(exc.args[1], dict):
        details = dict(exc.args[1])
    details["component_id"] = component_id
    return TextFitError(message, details)


def _place_lines(
    surface: PdfSurface,
    rect: PdfRect,
    fit: TextFitResult,
    *,
    align: TextAlign,
) -> tuple[TextLinePlacement, ...]:
    placements: list[TextLinePlacement] = []
    leading = max(0.0, fit.line_height_mm - fit.ascent_mm - fit.descent_mm)
    first_baseline_y = rect.y_mm + (leading / 2.0) + fit.ascent_mm
    for index, line in enumerate(fit.lines):
        width = surface.measure_text_width(line, fit.style)
        placements.append(
            TextLinePlacement(
                text=line,
                x_mm=aligned_x(rect, width, align=align),
                baseline_y_mm=first_baseline_y + index * fit.line_height_mm,
                width_mm=width,
            )
        )
    return tuple(placements)


def aligned_x(rect: PdfRect, width_mm: float, *, align: TextAlign) -> float:
    """Return where a line of this width starts in the box."""

    if align == TextAlign.CENTER:
        return rect.x_mm + max(0.0, (rect.width_mm - width_mm) / 2.0)
    if align == TextAlign.RIGHT:
        return rect.right_mm - width_mm
    return rect.x_mm


def _validate_component_id(component_id: str) -> None:
    if not component_id.strip():
        raise ValueError("component_id must be non-empty")


def _require_positive_rect(rect: PdfRect, *, component_id: str) -> None:
    if rect.width_mm <= 0:
        raise ValueError(f"{component_id} width must be positive")
    if rect.height_mm <= 0:
        raise ValueError(f"{component_id} height must be positive")


def _line_bounds(
    start_x_mm: float,
    start_y_mm: float,
    end_x_mm: float,
    end_y_mm: float,
    line_width_mm: float,
) -> PdfRect:
    x_mm = min(start_x_mm, end_x_mm)
    y_mm = min(start_y_mm, end_y_mm)
    width_mm = max(abs(end_x_mm - start_x_mm), line_width_mm)
    height_mm = max(abs(end_y_mm - start_y_mm), line_width_mm)
    return PdfRect(x_mm, y_mm, width_mm, height_mm)


__all__ = [
    "BoxPlacement",
    "Ellipse",
    "EllipsePlan",
    "ImageBox",
    "ImageBoxPlan",
    "Line",
    "LinePlan",
    "MINIMUM_TEXT_SIZE_PT",
    "Panel",
    "PanelPlan",
    "PlacedText",
    "PlacedTextPlan",
    "Rule",
    "RulePlan",
    "TextAlign",
    "TextBox",
    "TextBoxPlan",
    "TextLinePlacement",
    "TextPlacement",
    "TextPlan",
    "VectorPath",
    "VectorPathPlan",
    "aligned_x",
    "component_text_fit_error",
    "used_text_rect",
]
