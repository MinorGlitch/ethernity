"""Measured text fitting for direct PDF layout components."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from math import floor

from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.types import TextStyle

_SHRINK_STEP_PT = 0.25
_DEFAULT_MIN_SIZE_RATIO = 0.75
_DEFAULT_MIN_SIZE_PT = 4.0


class TextFitPolicy(StrEnum):
    """Explicit choices for handling text that may exceed a layout box."""

    FAIL = "fail"
    WRAP = "wrap"
    SHRINK = "shrink"
    SPLIT = "split"

    def __str__(self) -> str:
        return f"{type(self).__name__}.{self.name}"


class TextFitError(ValueError):
    """Raised when text cannot fit under the requested policy."""


@dataclass(frozen=True)
class TextFitResult:
    """Measured text placement result."""

    lines: tuple[str, ...]
    style: TextStyle
    policy: TextFitPolicy
    line_height_mm: float
    width_mm: float
    height_mm: float
    ascent_mm: float
    descent_mm: float
    overflow_lines: tuple[str, ...] = ()

    @property
    def split(self) -> bool:
        return bool(self.overflow_lines)


def fit_text_to_width(
    surface: PdfSurface,
    text: str,
    style: TextStyle,
    *,
    max_width_mm: float,
    max_lines: int | None = None,
    max_height_mm: float | None = None,
    policy: TextFitPolicy = TextFitPolicy.WRAP,
    min_size_pt: float | None = None,
    line_height_multiplier: float = 1.2,
) -> TextFitResult:
    """Measure text against a width and return lines that can be painted safely."""

    if max_width_mm <= 0:
        raise ValueError("max_width_mm must be positive")
    if max_lines is not None and max_lines <= 0:
        raise ValueError("max_lines must be positive")
    if max_height_mm is not None and max_height_mm <= 0:
        raise ValueError("max_height_mm must be positive")

    if policy == TextFitPolicy.FAIL:
        return _fit_without_wrapping(
            surface,
            text,
            style,
            max_width_mm=max_width_mm,
            max_lines=max_lines,
            max_height_mm=max_height_mm,
            line_height_multiplier=line_height_multiplier,
        )
    if policy == TextFitPolicy.SHRINK:
        return _fit_with_shrink(
            surface,
            text,
            style,
            max_width_mm=max_width_mm,
            max_lines=max_lines,
            max_height_mm=max_height_mm,
            min_size_pt=min_size_pt,
            line_height_multiplier=line_height_multiplier,
        )

    lines = _wrap_text(surface, text, style, max_width_mm=max_width_mm)
    result = _build_result(
        surface, lines, style, policy=policy, line_height_multiplier=line_height_multiplier
    )
    line_limit = _line_limit(result, max_lines=max_lines, max_height_mm=max_height_mm)
    if policy == TextFitPolicy.SPLIT and line_limit is not None and len(lines) > line_limit:
        return _build_result(
            surface,
            lines[:line_limit],
            style,
            policy=policy,
            overflow_lines=lines[line_limit:],
            line_height_multiplier=line_height_multiplier,
        )
    if line_limit is not None and len(lines) > line_limit:
        raise TextFitError(
            "wrapped text exceeds max_lines",
            {
                "line_count": len(lines),
                "max_lines": line_limit,
                "policy": policy.value,
            },
        )
    return result


def _fit_without_wrapping(
    surface: PdfSurface,
    text: str,
    style: TextStyle,
    *,
    max_width_mm: float,
    max_lines: int | None,
    max_height_mm: float | None,
    line_height_multiplier: float,
) -> TextFitResult:
    lines = tuple(_source_lines(text))
    if max_lines is not None and len(lines) > max_lines:
        raise TextFitError(
            "text exceeds max_lines",
            {"line_count": len(lines), "max_lines": max_lines, "policy": TextFitPolicy.FAIL},
        )
    too_wide = [line for line in lines if surface.measure_text_width(line, style) > max_width_mm]
    if too_wide:
        raise TextFitError(
            "text exceeds max_width_mm",
            {"max_width_mm": max_width_mm, "line": too_wide[0]},
        )
    result = _build_result(
        surface,
        lines,
        style,
        policy=TextFitPolicy.FAIL,
        line_height_multiplier=line_height_multiplier,
    )
    line_limit = _line_limit(result, max_lines=max_lines, max_height_mm=max_height_mm)
    if line_limit is not None and len(lines) > line_limit:
        raise TextFitError("text exceeds box height", {"max_lines": line_limit})
    return result


def _fit_with_shrink(
    surface: PdfSurface,
    text: str,
    style: TextStyle,
    *,
    max_width_mm: float,
    max_lines: int | None,
    max_height_mm: float | None,
    min_size_pt: float | None,
    line_height_multiplier: float,
) -> TextFitResult:
    resolved_min_size = _resolve_min_size(style, min_size_pt)
    for current_size in shrink_sizes(style.size_pt, resolved_min_size):
        candidate_style = replace(style, size_pt=current_size)
        try:
            lines = _wrap_text(surface, text, candidate_style, max_width_mm=max_width_mm)
            result = _build_result(
                surface,
                lines,
                candidate_style,
                policy=TextFitPolicy.SHRINK,
                line_height_multiplier=line_height_multiplier,
            )
            line_limit = _line_limit(result, max_lines=max_lines, max_height_mm=max_height_mm)
            if line_limit is None or len(lines) <= line_limit:
                return result
        except TextFitError:
            # Width and height failures can both disappear at a smaller size.
            pass
    raise TextFitError(
        "text cannot shrink enough to fit",
        {
            "size_pt": style.size_pt,
            "min_size_pt": resolved_min_size,
            "max_lines": max_lines,
            "max_height_mm": max_height_mm,
        },
    )


def shrink_sizes(size_pt: float, min_size_pt: float) -> Iterator[float]:
    """Yield the sizes to try, from the given one down to the minimum."""

    yield size_pt
    while size_pt > min_size_pt:
        size_pt = max(min_size_pt, round(size_pt - _SHRINK_STEP_PT, 2))
        yield size_pt


def _line_limit(
    result: TextFitResult, *, max_lines: int | None, max_height_mm: float | None
) -> int | None:
    if max_height_mm is None:
        return max_lines
    height_limit = floor((max_height_mm + 1e-9) / result.line_height_mm)
    if height_limit <= 0:
        raise TextFitError(
            "text box height cannot fit one line",
            {"height_mm": max_height_mm, "line_height_mm": result.line_height_mm},
        )
    return height_limit if max_lines is None else min(height_limit, max_lines)


def _resolve_min_size(style: TextStyle, min_size_pt: float | None) -> float:
    resolved = (
        min_size_pt
        if min_size_pt is not None
        else max(_DEFAULT_MIN_SIZE_PT, style.size_pt * _DEFAULT_MIN_SIZE_RATIO)
    )
    if resolved <= 0:
        raise ValueError("min_size_pt must be positive")
    if resolved > style.size_pt:
        raise ValueError("min_size_pt cannot exceed the starting text size")
    return resolved


def _wrap_text(
    surface: PdfSurface,
    text: str,
    style: TextStyle,
    *,
    max_width_mm: float,
) -> tuple[str, ...]:
    wrapped: list[str] = []
    for line in _source_lines(text):
        wrapped.extend(_wrap_source_line(surface, line, style, max_width_mm=max_width_mm))
    return tuple(wrapped)


def _source_lines(text: str) -> tuple[str, ...]:
    if text == "":
        return ("",)
    return tuple(text.splitlines() or ("",))


def _wrap_source_line(
    surface: PdfSurface,
    line: str,
    style: TextStyle,
    *,
    max_width_mm: float,
) -> tuple[str, ...]:
    def measure(start: int, end: int) -> float:
        return surface.measure_text_width(line[start:end], style)

    spans = wrapped_spans(line, measure, max_width_mm=max_width_mm)
    return tuple(line[start:end] for start, end in spans)


def wrapped_spans(
    line: str, measure: Callable[[int, int], float], *, max_width_mm: float
) -> tuple[tuple[int, int], ...]:
    """Break one line at spaces, or inside words that are too long, without the spaces between.

    ``measure`` returns the width of the characters from a start up to an end.
    """

    if line == "":
        return ((0, 0),)

    wrapped: list[tuple[int, int]] = []
    start = end = 0
    word_start = 0
    for word in line.split(" "):
        word_end = word_start + len(word)
        if start == end:
            start = word_start
        if measure(start, word_end) <= max_width_mm:
            end = word_end
        else:
            if end > start:
                wrapped.append((start, end))
            start, end = word_start, word_end
            if measure(start, end) > max_width_mm:
                *full, (start, end) = _broken_word(
                    line, start, end, measure, max_width_mm=max_width_mm
                )
                wrapped.extend(full)
        word_start = word_end + 1

    if end > start:
        wrapped.append((start, end))
    return tuple(wrapped)


def _broken_word(
    line: str,
    start: int,
    end: int,
    measure: Callable[[int, int], float],
    *,
    max_width_mm: float,
) -> list[tuple[int, int]]:
    pieces: list[tuple[int, int]] = []
    for index in range(start, end):
        if measure(index, index + 1) > max_width_mm:
            raise TextFitError(
                "single character exceeds max_width_mm",
                {"max_width_mm": max_width_mm, "character": line[index]},
            )
        if index > start and measure(start, index + 1) > max_width_mm:
            pieces.append((start, index))
            start = index
    return [*pieces, (start, end)]


def _build_result(
    surface: PdfSurface,
    lines: Sequence[str],
    style: TextStyle,
    *,
    policy: TextFitPolicy,
    line_height_multiplier: float,
    overflow_lines: Sequence[str] = (),
) -> TextFitResult:
    line_tuple = tuple(lines)
    line_height = surface.line_height(style, multiplier=line_height_multiplier)
    ink_metrics = [surface.text_ink_metrics(line, style) for line in line_tuple]
    ascent = max((metrics.ascent_mm for metrics in ink_metrics), default=0.0)
    descent = max((metrics.descent_mm for metrics in ink_metrics), default=0.0)
    line_height = max(line_height, ascent + descent)
    widths = [surface.measure_text_width(line, style) for line in line_tuple]
    return TextFitResult(
        lines=line_tuple,
        style=style,
        policy=policy,
        line_height_mm=line_height,
        width_mm=max(widths, default=0.0),
        height_mm=len(line_tuple) * line_height,
        ascent_mm=ascent,
        descent_mm=descent,
        overflow_lines=tuple(overflow_lines),
    )


__all__ = [
    "TextFitError",
    "TextFitPolicy",
    "TextFitResult",
    "fit_text_to_width",
    "shrink_sizes",
    "wrapped_spans",
]
