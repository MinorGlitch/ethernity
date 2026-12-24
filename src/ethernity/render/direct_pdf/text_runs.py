"""One text box made of runs that have their own style and share baselines."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from ethernity.render.direct_pdf.components import (
    PlacedText,
    PlacedTextPlan,
    TextAlign,
    TextPlacement,
    aligned_x,
    component_text_fit_error,
    used_text_rect,
)
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import (
    TextFitError,
    TextFitPolicy,
    shrink_sizes,
    wrapped_spans,
)
from ethernity.render.direct_pdf.types import PdfRect, TextStyle


@dataclass(frozen=True)
class StyledRun:
    """Text in one style. Spaces between runs belong to the text of a run."""

    text: str
    style: TextStyle


@dataclass(frozen=True)
class _RunLine:
    """One measured line: its runs, their full width, and its place below the line before."""

    runs: tuple[StyledRun, ...]
    width_mm: float
    height_mm: float
    ascent_mm: float
    descent_mm: float


@dataclass(frozen=True)
class RunsBox:
    """A measured text component whose words may change style anywhere, even inside a word."""

    component_id: str
    runs: tuple[StyledRun, ...]
    policy: TextFitPolicy = TextFitPolicy.WRAP
    align: TextAlign = TextAlign.LEFT
    min_size_pt: float = 6.0
    line_height_multiplier: float = 1.2
    max_lines: int | None = None

    def plan(self, surface: PdfSurface, rect: PdfRect) -> PlacedTextPlan:
        """Measure the runs into the rectangle before painting."""

        if rect.width_mm <= 0 or rect.height_mm <= 0:
            raise ValueError(f"{self.component_id} needs a box with a width and a height")
        try:
            lines = self._fitted_lines(surface, rect)
        except TextFitError as exc:
            raise component_text_fit_error(self.component_id, exc) from exc
        pieces = self._place(surface, rect, lines)
        # Wrapped spaces leave no line.
        printed = [run for line in lines for run in line.runs] or self.runs
        layout = TextPlacement(
            component_id=self.component_id,
            rect=rect,
            used_rect=used_text_rect(surface, rect, pieces),
            policy=self.policy,
            line_count=len(lines),
            overflow_line_count=0,
            font_size_pt=min(run.style.size_pt for run in printed),
            overflow=False,
        )
        return PlacedTextPlan(self.component_id, pieces, layout)

    def height_mm(self, surface: PdfSurface, width_mm: float) -> float:
        """Return the height that the runs need at this width without shrinking."""

        return sum(line.height_mm for line in self._lines(surface, self.runs, width_mm))

    def _fitted_lines(self, surface: PdfSurface, rect: PdfRect) -> tuple[_RunLine, ...]:
        if self.policy != TextFitPolicy.SHRINK:
            return self._checked_lines(surface, self.runs, rect)
        # An empty value or a space between two runs has no size that must stay readable.
        sizes = [run.style.size_pt for run in self.runs if run.text.strip()] or [self.min_size_pt]
        largest, smallest = max(sizes), min(sizes)
        if self.min_size_pt > smallest:
            raise ValueError(
                f"{self.component_id}: min_size_pt cannot exceed the starting text size"
            )
        runs = self.runs
        # The smallest run reaches the minimum when the largest has the last of these sizes.
        for size in shrink_sizes(largest, largest * self.min_size_pt / smallest):
            if size < largest:
                runs = self._scaled(size / largest)
            try:
                return self._checked_lines(surface, runs, rect)
            except TextFitError:
                continue
        raise TextFitError(
            "text cannot shrink enough to fit",
            {"size_pt": largest, "min_size_pt": self.min_size_pt},
        )

    def _scaled(self, factor: float) -> tuple[StyledRun, ...]:
        return tuple(
            replace(
                run,
                style=replace(
                    run.style,
                    size_pt=min(
                        run.style.size_pt,
                        max(self.min_size_pt, round(run.style.size_pt * factor, 2)),
                    ),
                ),
            )
            for run in self.runs
        )

    def _checked_lines(
        self, surface: PdfSurface, runs: Sequence[StyledRun], rect: PdfRect
    ) -> tuple[_RunLine, ...]:
        lines = self._lines(surface, runs, rect.width_mm)
        if self.max_lines is not None and len(lines) > self.max_lines:
            raise TextFitError(
                "text exceeds max_lines",
                {"line_count": len(lines), "max_lines": self.max_lines},
            )
        height_mm = sum(line.height_mm for line in lines)
        if height_mm > rect.height_mm + 1e-9:
            raise TextFitError(
                "text height exceeds box height",
                {"height_mm": height_mm, "box_height_mm": rect.height_mm},
            )
        return lines

    def _lines(
        self, surface: PdfSurface, runs: Sequence[StyledRun], width_mm: float
    ) -> tuple[_RunLine, ...]:
        text = "".join(run.text for run in runs)
        inks = _style_extents(surface, runs)
        lines = []
        for start, end in self._line_spans(surface, runs, text, width_mm):
            parts = _runs_between(runs, start, end)
            ascent = max(inks[run.style][0] for run in parts)
            descent = max(inks[run.style][1] for run in parts)
            font_height = max(
                surface.line_height(run.style, multiplier=self.line_height_multiplier)
                for run in parts
            )
            width = _width(surface, parts)
            lines.append(
                _RunLine(parts, width, max(font_height, ascent + descent), ascent, descent)
            )
        return tuple(lines)

    def _line_spans(
        self, surface: PdfSurface, runs: Sequence[StyledRun], text: str, width_mm: float
    ) -> list[tuple[int, int]]:
        """Return where each printed line starts and ends in the joined text."""

        spans = []
        line_start = 0
        for source in text.splitlines(keepends=True) or [""]:
            line = "".join(source.splitlines())
            offset = line_start

            def measure(start: int, end: int, offset: int = offset) -> float:
                return _width(surface, _runs_between(runs, offset + start, offset + end))

            if self.policy != TextFitPolicy.FAIL:
                wrapped = wrapped_spans(line, measure, max_width_mm=width_mm)
                spans.extend((offset + start, offset + end) for start, end in wrapped)
            elif measure(0, len(line)) > width_mm:
                raise TextFitError(
                    "text exceeds max_width_mm", {"max_width_mm": width_mm, "line": line}
                )
            else:
                spans.append((offset, offset + len(line)))
            line_start += len(source)
        return spans

    def _place(
        self, surface: PdfSurface, rect: PdfRect, lines: Sequence[_RunLine]
    ) -> tuple[PlacedText, ...]:
        pieces = []
        top = rect.y_mm
        for line in lines:
            leading = line.height_mm - line.ascent_mm - line.descent_mm
            baseline = top + leading / 2 + line.ascent_mm
            x = aligned_x(rect, line.width_mm, align=self.align)
            for run in line.runs:
                width = surface.measure_text_width(run.text, run.style)
                if run.text:
                    pieces.append(PlacedText(run.text, x, baseline, width, run.style))
                x += width
            top += line.height_mm
        return tuple(pieces)


def _runs_between(runs: Sequence[StyledRun], start: int, end: int) -> tuple[StyledRun, ...]:
    """Return the runs, cut to the characters from start to end; an empty line keeps one style."""

    parts = []
    run_start = 0
    here = runs[0]
    for run in runs:
        run_end = run_start + len(run.text)
        if run_start <= start and run.text:
            here = run
        text = run.text[max(0, start - run_start) : max(0, end - run_start)]
        if text:
            parts.append(StyledRun(text, run.style))
        run_start = run_end
    return tuple(parts) or (StyledRun("", here.style),)


def _width(surface: PdfSurface, runs: Sequence[StyledRun]) -> float:
    return sum(surface.measure_text_width(run.text, run.style) for run in runs)


def _style_extents(
    surface: PdfSurface, runs: Sequence[StyledRun]
) -> dict[TextStyle, tuple[float, float]]:
    """Measure each style over all of its text, so that its lines are evenly spaced."""

    texts: dict[TextStyle, str] = {}
    for run in runs:
        texts[run.style] = texts.get(run.style, "") + "".join(run.text.splitlines())
    extents = {}
    for style, text in texts.items():
        ink = surface.text_ink_metrics(text, style)
        extents[style] = (ink.ascent_mm, ink.descent_mm)
    return extents


__all__ = ["RunsBox", "StyledRun"]
