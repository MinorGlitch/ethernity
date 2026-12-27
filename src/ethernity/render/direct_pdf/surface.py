"""Drawing and text measurement for direct PDF rendering through `fpdf2`."""

from __future__ import annotations

from collections.abc import Sequence, Set
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Protocol, cast

from fontTools.pens.boundsPen import BoundsPen
from fpdf import FPDF
from fpdf.fonts import CoreFont, TTFFont
from fpdf.structure_tree import StructElem

from ethernity.render.direct_pdf.types import (
    FontStyle,
    PdfColor,
    PdfRect,
    TextInkMetrics,
    TextStyle,
)
from ethernity.render.geometry import Bounds, Outline, text_matrix
from ethernity.render.types import POINT_TO_MM, RenderTextMetadata

# Laying out a page measures each text about ten times: for the width of a line, the height of a
# row, and the place of both. More than the texts of a page need not be kept.
_MEASUREMENTS_KEPT = 1024


class _PdfContentStream(Protocol):
    def _out(self, value: str) -> None: ...

    def _set_font_for_page(self, font: CoreFont | TTFFont, font_size_pt: float) -> str: ...


class PdfSurface(Protocol):
    """Minimal drawing and measurement interface for direct PDF rendering."""

    def add_page(self) -> None:
        """Append a page to the output document."""

    def set_creation_date(self, value: datetime) -> None:
        """Set deterministic PDF creation metadata before pages are emitted."""

    def register_ttf_font(self, family: str, path: str | Path, *, style: FontStyle = "") -> None:
        """Register a TrueType/OpenType font for later measurement and painting."""

    def measure_text_width(self, text: str, style: TextStyle) -> float:
        """Return the width of text in millimeters for the supplied style."""

    def line_height(self, style: TextStyle, *, multiplier: float = 1.2) -> float:
        """Return a default line height in millimeters for the supplied style."""

    def text_ink_metrics(self, text: str, style: TextStyle) -> TextInkMetrics:
        """Return glyph ink extents relative to the baseline in millimeters."""

    def draw_text(self, x_mm: float, baseline_y_mm: float, text: str, style: TextStyle) -> None:
        """Draw text at a PDF baseline coordinate."""

    def glyph_ink(self, character: str, style: TextStyle) -> Bounds | None:
        """Return the bounds of a glyph from its place on the baseline; a blank one has none."""

    def draw_turned_text(
        self, x_mm: float, baseline_y_mm: float, text: str, style: TextStyle, angle_deg: float
    ) -> None:
        """Draw text whose baseline starts at a point and is turned clockwise about it."""

    def begin_text_metadata(self, metadata: RenderTextMetadata) -> None:
        """Mark a recovery value so extracted fallback text excludes secret data."""

    def end_text_metadata(self) -> None:
        """Finish a marked recovery value."""

    def draw_rect(
        self,
        rect: PdfRect,
        *,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        """Draw a stroked and/or filled rectangle."""

    def draw_rounded_rect(
        self,
        rect: PdfRect,
        *,
        corner_radius_mm: float,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        """Draw a stroked and/or filled rounded rectangle."""

    def draw_ellipse(
        self,
        rect: PdfRect,
        *,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        """Draw a stroked and/or filled ellipse bounded by a rectangle."""

    def draw_line(
        self,
        start_x_mm: float,
        start_y_mm: float,
        end_x_mm: float,
        end_y_mm: float,
        *,
        color: PdfColor,
        line_width_mm: float = 0.2,
    ) -> None:
        """Draw a straight line segment."""

    def draw_path(
        self,
        outlines: Sequence[Outline],
        *,
        closed: bool = True,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        """Draw outlines of straight lines and cubic curves as one stroked and/or filled shape."""

    def draw_image_bytes(self, image: bytes, rect: PdfRect) -> None:
        """Draw an encoded image byte payload into a rectangle."""

    def output(self, path: str | Path) -> None:
        """Write the PDF to disk."""


class FpdfSurface:
    """`PdfSurface` implementation backed by `fpdf2`."""

    def __init__(self, *, page_width_mm: float, page_height_mm: float) -> None:
        self._pdf = FPDF(unit="mm", format=(page_width_mm, page_height_mm))
        self._pdf.set_auto_page_break(False)
        self._registered_fonts: set[tuple[str, FontStyle]] = set()
        self._pending_fonts: dict[tuple[str, FontStyle], Path] = {}
        self._glyph_bounds: dict[tuple[str, str], tuple[float, float]] = {}
        self._glyph_ink: dict[tuple[str, str], Bounds | None] = {}
        self._page_text: StructElem | None = None
        self._page_text_parent = 0
        self._page_text_count = 0
        self._text_width = lru_cache(_MEASUREMENTS_KEPT)(self._measured_text_width)
        self._text_ink = lru_cache(_MEASUREMENTS_KEPT)(self._measured_text_ink)

    def close(self) -> None:
        """Close the font files that this surface read. It measures and paints nothing after."""
        self.forget_measurements()
        for font in self._pdf.fonts.values():
            if isinstance(font, TTFFont):
                font.close()

    def add_page(self) -> None:
        self._pdf.add_page()
        self._page_text = None
        self._page_text_count = 0

    def set_creation_date(self, value: datetime) -> None:
        self._pdf.set_creation_date(value)

    def register_ttf_font(self, family: str, path: str | Path, *, style: FontStyle = "") -> None:
        font_path = Path(path)
        if not font_path.is_file():
            raise FileNotFoundError(font_path)
        key = (family, style)
        if key not in self._registered_fonts:
            self._registered_fonts.add(key)
            self._pending_fonts[key] = font_path
            # The family may have been measured with the standard font of its name.
            self.forget_measurements()

    def forget_measurements(self) -> None:
        """Drop the texts that were measured, which can be private, and their sizes."""
        self._text_width.cache_clear()
        self._text_ink.cache_clear()

    def measure_text_width(self, text: str, style: TextStyle) -> float:
        return self._text_width(text, style)

    def _measured_text_width(self, text: str, style: TextStyle) -> float:
        self._set_text_style(style)
        return float(self._pdf.get_string_width(text))

    def line_height(self, style: TextStyle, *, multiplier: float = 1.2) -> float:
        if multiplier <= 0:
            raise ValueError("multiplier must be positive")
        return style.size_pt * POINT_TO_MM * multiplier

    def text_ink_metrics(self, text: str, style: TextStyle) -> TextInkMetrics:
        return self._text_ink(text, style)

    def _measured_text_ink(self, text: str, style: TextStyle) -> TextInkMetrics:
        self._set_text_style(style)
        if not text.strip():
            return TextInkMetrics(0.0, 0.0)
        font = self._pdf.current_font
        if isinstance(font, TTFFont) and style.family.lower() not in {
            "helvetica",
            "courier",
            "times",
        }:
            glyph_set = font.ttfont.getGlyphSet()
            bottom, top = 0.0, 0.0
            for character in set(text):
                glyph_name = font.cmap.get(ord(character), ".notdef")
                key = (font.fontkey, glyph_name)
                if key not in self._glyph_bounds:
                    pen = BoundsPen(glyph_set)
                    glyph_set[glyph_name].draw(pen)
                    self._glyph_bounds[key] = (
                        (pen.bounds[1], pen.bounds[3]) if pen.bounds else (0.0, 0.0)
                    )
                glyph_bottom, glyph_top = self._glyph_bounds[key]
                bottom = min(bottom, glyph_bottom)
                top = max(top, glyph_top)
            scale = style.size_pt * POINT_TO_MM / font.ttfont["head"].unitsPerEm
            return TextInkMetrics(top * scale, -bottom * scale)

        # Preserve the template's standard-family line boxes when embedding their
        # replacements. These extents include accented capitals and descenders.
        ascent, descent = _core_font_extents(style.family)
        scale = style.size_pt * POINT_TO_MM / 1000.0
        return TextInkMetrics(ascent * scale, descent * scale)

    def draw_text(self, x_mm: float, baseline_y_mm: float, text: str, style: TextStyle) -> None:
        self._set_text_style(style)
        self._set_text_color(style.color)
        self._begin_reading_order_text()
        self._pdf.text(x=x_mm, y=baseline_y_mm, text=text)
        cast(_PdfContentStream, self._pdf)._out("EMC")

    def _begin_reading_order_text(self) -> None:
        """Tag text in paint order, so copied text does not depend on a viewer's guess.

        Without tags, some viewers read a separate number column before its payload lines.
        Each page has one structure element listing its text, which keeps long guides small.
        """
        content_id = self._page_text_count
        self._page_text_count += 1
        builder = self._pdf.struct_builder
        page = self._pdf.page
        if self._page_text is None:
            self._page_text, self._page_text_parent = builder.add_marked_content(
                page, "/P", content_id
            )
            self._pdf.pages[page].struct_parents = self._page_text_parent
        else:
            self._page_text.k.append(content_id)
            parents = builder.struct_tree_root.parent_tree.nums[self._page_text_parent]
            parents.append(self._page_text)
        cast(_PdfContentStream, self._pdf)._out(f"/P <</MCID {content_id}>> BDC")

    def glyph_ink(self, character: str, style: TextStyle) -> Bounds | None:
        self._set_text_style(style)
        if not character.strip():
            return None
        font = self._pdf.current_font
        if not isinstance(font, TTFFont):
            ascent, descent = _core_font_extents(style.family)
            scale = style.size_pt * POINT_TO_MM / 1000.0
            width = float(self._pdf.get_string_width(character))
            return 0.0, -ascent * scale, width, descent * scale
        key = (font.fontkey, character)
        if key not in self._glyph_ink:
            pen = BoundsPen(font.ttfont.getGlyphSet())
            pen.glyphSet[font.cmap.get(ord(character), ".notdef")].draw(pen)
            self._glyph_ink[key] = pen.bounds
        bounds = self._glyph_ink[key]
        if bounds is None:
            return None
        scale = style.size_pt * POINT_TO_MM / font.ttfont["head"].unitsPerEm
        left, bottom, right, top = bounds
        return left * scale, -top * scale, right * scale, -bottom * scale

    def draw_turned_text(
        self, x_mm: float, baseline_y_mm: float, text: str, style: TextStyle, angle_deg: float
    ) -> None:
        # FPDF.rotation() rounds its matrix to four decimals, too few for the check of the
        # printed page. The color stays inside "q" and "Q", as FPDF.text() writes it.
        self._set_text_style(style)
        font = cast(CoreFont | TTFFont, self._pdf.current_font)
        stream = cast(_PdfContentStream, self._pdf)
        if not self._pdf.current_font_is_set_on_page:
            stream._out(stream._set_font_for_page(font, self._pdf.font_size_pt))
        matrix = " ".join(f"{value:.6f}" for value in text_matrix(angle_deg))
        place = self._point_operands((x_mm, baseline_y_mm))
        encoded = font.encode_text(self._pdf.normalize_text(text))
        self._begin_reading_order_text()
        stream._out(f"q {_color_operands(style.color)} rg BT {matrix} {place} Tm {encoded} ET Q")
        stream._out("EMC")

    def begin_text_metadata(self, metadata: RenderTextMetadata) -> None:
        # Marked-content tags carry structure without changing page appearance.
        cast(_PdfContentStream, self._pdf)._out(f"/{metadata.role} BMC")

    def end_text_metadata(self) -> None:
        cast(_PdfContentStream, self._pdf)._out("EMC")

    def draw_rect(
        self,
        rect: PdfRect,
        *,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        style = self._begin_shape(stroke, fill, line_width_mm)
        self._pdf.rect(
            x=rect.x_mm,
            y=rect.y_mm,
            w=rect.width_mm,
            h=rect.height_mm,
            style=style,
        )

    def draw_rounded_rect(
        self,
        rect: PdfRect,
        *,
        corner_radius_mm: float,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        if corner_radius_mm <= 0:
            raise ValueError("corner_radius_mm must be positive")
        style = self._begin_shape(stroke, fill, line_width_mm)
        self._pdf.rect(
            x=rect.x_mm,
            y=rect.y_mm,
            w=rect.width_mm,
            h=rect.height_mm,
            style=style,
            round_corners=True,
            corner_radius=corner_radius_mm,
        )

    def draw_ellipse(
        self,
        rect: PdfRect,
        *,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        style = self._begin_shape(stroke, fill, line_width_mm)
        self._pdf.ellipse(
            x=rect.x_mm,
            y=rect.y_mm,
            w=rect.width_mm,
            h=rect.height_mm,
            style=style,
        )

    def draw_line(
        self,
        start_x_mm: float,
        start_y_mm: float,
        end_x_mm: float,
        end_y_mm: float,
        *,
        color: PdfColor,
        line_width_mm: float = 0.2,
    ) -> None:
        if line_width_mm <= 0:
            raise ValueError("line_width_mm must be positive")
        self._pdf.set_line_width(line_width_mm)
        self._set_draw_color(color)
        self._pdf.line(start_x_mm, start_y_mm, end_x_mm, end_y_mm)

    def draw_path(
        self,
        outlines: Sequence[Outline],
        *,
        closed: bool = True,
        stroke: PdfColor | None = None,
        fill: PdfColor | None = None,
        line_width_mm: float = 0.2,
    ) -> None:
        _require_paint(stroke, fill, line_width_mm)
        if fill is not None and not closed:
            raise ValueError("an open path has no fill")
        # fpdf2 keeps its own record of colors and widths, so these stay inside "q" and "Q".
        # Round joins keep the line within half its width of the outline.
        operators = ["q 1 j 0 J"]
        if fill is not None:
            operators.append(f"{_color_operands(fill)} rg")
        if stroke is not None:
            operators.append(f"{_color_operands(stroke)} RG {line_width_mm * self._pdf.k:.4f} w")
        for outline in outlines:
            start, *segments = outline
            operators.append(f"{self._point_operands(start)} m")
            for segment in segments:
                operator = "l" if len(segment) == 2 else "c"
                operators.append(f"{self._point_operands(segment)} {operator}")
            if closed:
                operators.append("h")
        paint = "f" if stroke is None else "S" if fill is None else "B"
        operators.append(f"{paint} Q")
        cast(_PdfContentStream, self._pdf)._out("\n".join(operators))

    def draw_image_bytes(self, image: bytes, rect: PdfRect) -> None:
        if not image:
            raise ValueError("image must be non-empty")
        self._pdf.image(
            BytesIO(image),
            x=rect.x_mm,
            y=rect.y_mm,
            w=rect.width_mm,
            h=rect.height_mm,
        )

    def output(self, path: str | Path) -> None:
        output_path = Path(path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        self._pdf.output(str(output_path))

    @property
    def registered_fonts(self) -> Set[tuple[str, FontStyle]]:
        return frozenset(self._registered_fonts)

    def _set_text_style(self, style: TextStyle) -> None:
        key = (style.family, style.style)
        if key in self._pending_fonts:
            # Parse only fonts this document measures or paints. Each surface
            # keeps its own font objects and glyph subsets.
            self._pdf.add_font(
                f"embedded-{style.family}", style.style, str(self._pending_fonts[key])
            )
            del self._pending_fonts[key]
        # fpdf2 reserves the standard PDF names for unembedded fonts.
        family = f"embedded-{style.family}" if key in self._registered_fonts else style.family
        self._pdf.set_font(family, style=style.style, size=cast(int, style.size_pt))
        self._pdf.set_char_spacing(style.char_spacing_pt)

    def _begin_shape(
        self, stroke: PdfColor | None, fill: PdfColor | None, line_width_mm: float
    ) -> str:
        """Set the shape's colors and line width; return the matching fpdf2 paint style."""

        _require_paint(stroke, fill, line_width_mm)
        self._pdf.set_line_width(line_width_mm)
        if stroke is not None:
            self._set_draw_color(stroke)
        if fill is not None:
            self._set_fill_color(fill)
        if stroke is None:
            return "F"
        return "D" if fill is None else "DF"

    def _point_operands(self, values: Sequence[float]) -> str:
        """Write x and y values on the page as PDF points, which count from the bottom."""

        scale, height = self._pdf.k, self._pdf.h
        return " ".join(
            f"{((height - value) if index % 2 else value) * scale:.4f}"
            for index, value in enumerate(values)
        )

    def _set_text_color(self, color: PdfColor) -> None:
        self._pdf.set_text_color(color.red, color.green, color.blue)

    def _set_draw_color(self, color: PdfColor) -> None:
        self._pdf.set_draw_color(color.red, color.green, color.blue)

    def _set_fill_color(self, color: PdfColor) -> None:
        self._pdf.set_fill_color(color.red, color.green, color.blue)


def _require_paint(stroke: PdfColor | None, fill: PdfColor | None, line_width_mm: float) -> None:
    if stroke is None and fill is None:
        raise ValueError("stroke or fill is required")
    if line_width_mm <= 0:
        raise ValueError("line_width_mm must be positive")


def _color_operands(color: PdfColor) -> str:
    return " ".join(f"{value / 255:.4f}" for value in (color.red, color.green, color.blue))


def _core_font_extents(family: str) -> tuple[int, int]:
    normalized = family.lower()
    if normalized == "courier":
        return 805, 250
    if normalized == "times":
        return 935, 218
    if normalized == "symbol":
        return 1010, 293
    if normalized == "zapfdingbats":
        return 820, 143
    return 962, 228
