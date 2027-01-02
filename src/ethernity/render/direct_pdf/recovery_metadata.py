"""A printable recovery passphrase as lines, each made for the page that prints it.

The lines are cut into pages by ``flow.break_rows``; what stays here is how a passphrase is
written down so that it can be read back without loss.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from ethernity.render.direct_pdf import flow
from ethernity.render.direct_pdf.page import PaintPlan
from ethernity.render.direct_pdf.surface import PdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitPolicy, fit_text_to_width
from ethernity.render.direct_pdf.types import PdfRect, TextStyle
from ethernity.render.recovery_meta import (
    PASSPHRASE_JSON_PARTS_LABEL,
    PASSPHRASE_PRINT_MODE_JSON_PARTS,
    PASSPHRASE_PRINT_MODE_LITERAL,
    RecoveryMeta,
    decode_printed_passphrase,
)

PASSPHRASE_PARTS_INSTRUCTIONS = (
    "JSON-decode each quoted part, then concatenate the decoded values in numeric order. "
    "Never concatenate the quoted or escaped source text."
)
PASSPHRASE_LITERAL_INSTRUCTIONS = (
    "Join every printed passphrase line with one ASCII space, in page and line order."
)
_PART_NUMBER_RESERVE = "999999/999999 "
_MAX_PART_COUNT = 999_999


@dataclass(frozen=True)
class RecoveryPassphrasePart:
    """One independently decodable, ordered JSON string part."""

    part_number: int
    total_parts: int
    encoded_json: str

    @property
    def line_text(self) -> str:
        digits = max(2, len(str(self.total_parts)))
        return f"{self.part_number:0{digits}d}/{self.total_parts:0{digits}d} {self.encoded_json}"


@dataclass(frozen=True)
class RecoveryPassphraseContinuationPage:
    """Passphrase parts assigned to one metadata continuation page."""

    page_index: int
    total_pages: int
    print_mode: str
    literal_lines: tuple[str, ...] = ()
    parts: tuple[RecoveryPassphrasePart, ...] = ()

    @property
    def lines(self) -> tuple[str, ...]:
        if self.print_mode == PASSPHRASE_PRINT_MODE_JSON_PARTS:
            return tuple(part.line_text for part in self.parts)
        return self.literal_lines

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def instructions(self) -> str:
        if self.print_mode == PASSPHRASE_PRINT_MODE_JSON_PARTS:
            return PASSPHRASE_PARTS_INSTRUCTIONS
        return PASSPHRASE_LITERAL_INSTRUCTIONS


@dataclass(frozen=True)
class RecoveryPassphrasePagination:
    """Inline metadata plus any overflow pages, with a lossless round-trip layout."""

    inline_meta: RecoveryMeta
    inline_parts: tuple[RecoveryPassphrasePart, ...] = ()
    continuation_pages: tuple[RecoveryPassphraseContinuationPage, ...] = ()

    @property
    def uses_json_parts(self) -> bool:
        return bool(self.inline_parts) or any(
            page.print_mode == PASSPHRASE_PRINT_MODE_JSON_PARTS for page in self.continuation_pages
        )

    @property
    def uses_literal_continuation(self) -> bool:
        return any(
            page.print_mode == PASSPHRASE_PRINT_MODE_LITERAL for page in self.continuation_pages
        )

    @property
    def all_parts(self) -> tuple[RecoveryPassphrasePart, ...]:
        return self.inline_parts + tuple(
            part for page in self.continuation_pages for part in page.parts
        )

    @property
    def printed_lines(self) -> tuple[str, ...]:
        if self.uses_json_parts:
            return tuple(part.line_text for part in self.all_parts)
        if self.uses_literal_continuation:
            return self.inline_meta.passphrase_lines + tuple(
                line for page in self.continuation_pages for line in page.literal_lines
            )
        return self.inline_meta.passphrase_lines

    def decoded_passphrase(self) -> str | None:
        if self.inline_meta.passphrase is None and not self.inline_meta.passphrase_lines:
            return None
        if self.uses_json_parts:
            return decode_printed_passphrase(
                tuple(part.line_text for part in self.all_parts),
                print_mode=PASSPHRASE_PRINT_MODE_JSON_PARTS,
            )
        if self.uses_literal_continuation:
            return " ".join(self.printed_lines)
        return decode_printed_passphrase(
            self.inline_meta.passphrase_lines,
            print_mode=self.inline_meta.passphrase_print_mode,
        )


@dataclass(frozen=True)
class PassphraseRoom:
    """The room a passphrase has: among the facts of the first page, then on pages of its own.

    The first room holds the guidance and, under it, the lines.
    """

    first: flow.Size
    later: flow.Size
    style: TextStyle
    guidance_style: TextStyle
    line_height: float = 1.15
    guidance_line_height: float = 1.15
    guidance_gap_mm: float = 1.0


@dataclass(frozen=True)
class _Line:
    """One line of a passphrase as a row: the text of its page prints it."""

    key: str
    text: str
    sizing: flow.Sizing

    def measure(self, width_mm: float | None) -> flow.Size:
        return flow.Size(width_mm or 0.0, 0.0)

    def place(self, rect: PdfRect) -> list[PaintPlan]:
        return []


def paginate_recovery_passphrase(
    surface: PdfSurface, meta: RecoveryMeta, room: PassphraseRoom
) -> RecoveryPassphrasePagination:
    """Keep a passphrase that fits among the facts there, and cut a longer one into pages.

    A passphrase that needs pages of its own is printed under guidance on how to join it
    again: as literal lines when each of its words fits a line, as JSON parts otherwise.
    """
    if meta.passphrase is None and not meta.passphrase_lines:
        return RecoveryPassphrasePagination(inline_meta=meta)
    text = _Text(surface, room)
    if flow.spare_rows((), room.later, text.line_height_mm) < 1:
        raise ValueError("passphrase: a page of its own has no room for a line")

    raw = _raw_passphrase(meta)
    lines = meta.passphrase_lines or ((meta.passphrase or ""),)
    width_mm = room.first.width_mm
    if meta.passphrase_print_mode == PASSPHRASE_PRINT_MODE_LITERAL and text.fits(
        raw.split(" "), width_mm
    ):
        pagination = _literal_lines(text, meta, raw.split(" "), "\n".join(lines))
    elif _fit_as_given(text, meta, lines) and text.fits(lines, width_mm):
        return RecoveryPassphrasePagination(inline_meta=meta)
    else:
        pagination = _json_parts(text, meta, raw)
    if pagination.decoded_passphrase() != raw:
        raise ValueError("recovery passphrase lines failed their lossless round trip")
    return pagination


@dataclass(frozen=True)
class _Text:
    """How a passphrase is measured, and the room its lines have on each page."""

    surface: PdfSurface
    room: PassphraseRoom

    @property
    def line_height_mm(self) -> float:
        return self.surface.line_height(self.room.style, multiplier=self.room.line_height)

    def width_mm(self, page: int) -> float:
        return (self.room.later if page else self.room.first).width_mm

    def fits(self, lines: Iterable[str], width_mm: float) -> bool:
        style = self.room.style
        return all(self.surface.measure_text_width(line, style) <= width_mm for line in lines)

    def wrapped(self, text: str, width_mm: float) -> tuple[str, ...]:
        return fit_text_to_width(
            self.surface,
            text,
            self.room.style,
            max_width_mm=width_mm,
            policy=TextFitPolicy.WRAP,
            line_height_multiplier=self.room.line_height,
        ).lines

    def line(self, number: int, text: str) -> _Line:
        return _Line(f"passphrase-line-{number}", text, flow.Sizing(height=self.line_height_mm))

    def cut(self, lines: flow.RowSource[_Line], guidance: str) -> list[tuple[str, ...]]:
        """Cut lines into pages, the first one under the guidance; return the text of each."""
        first = self.room.first
        under = flow.Size(first.width_mm, first.height_mm - self._guidance_height_mm(guidance))
        key = "passphrase under its guidance" if guidance else "passphrase"
        pages = flow.break_rows(lines, lambda page: self.room.later if page else under, key)
        return [tuple(line.text for line in page) for page in pages]

    def _guidance_height_mm(self, guidance: str) -> float:
        if not guidance:
            return 0.0
        wrapped = fit_text_to_width(
            self.surface,
            guidance,
            self.room.guidance_style,
            max_width_mm=self.room.first.width_mm,
            policy=TextFitPolicy.WRAP,
            line_height_multiplier=self.room.guidance_line_height,
        )
        return wrapped.height_mm + self.room.guidance_gap_mm


def _fit_as_given(text: _Text, meta: RecoveryMeta, lines: Sequence[str]) -> bool:
    """Return whether the lines fit among the facts as they came."""
    rows = [text.line(number, line) for number, line in enumerate(lines, start=1)]
    makers = [partial(_same, row) for row in rows]
    return len(text.cut(flow.ListRows(makers), meta.passphrase_instructions)) == 1


def _same(row: _Line, _page: int, _position: int) -> _Line:
    return row


def _literal_lines(
    text: _Text, meta: RecoveryMeta, words: Sequence[str], given: str
) -> RecoveryPassphrasePagination:
    first, *later = text.cut(_WrappedWords(text, words, given), meta.passphrase_instructions)
    if not later:
        return RecoveryPassphrasePagination(inline_meta=replace(meta, passphrase_lines=first))

    first, *later = text.cut(_WrappedWords(text, words, given), PASSPHRASE_LITERAL_INSTRUCTIONS)
    return RecoveryPassphrasePagination(
        inline_meta=replace(
            meta,
            passphrase_lines=first,
            passphrase_instructions=PASSPHRASE_LITERAL_INSTRUCTIONS,
        ),
        continuation_pages=tuple(
            RecoveryPassphraseContinuationPage(
                page_index=index,
                total_pages=len(later),
                print_mode=PASSPHRASE_PRINT_MODE_LITERAL,
                literal_lines=lines,
            )
            for index, lines in enumerate(later, start=1)
        ),
    )


def _json_parts(text: _Text, meta: RecoveryMeta, raw: str) -> RecoveryPassphrasePagination:
    pages = text.cut(_Fragments(text, raw), PASSPHRASE_PARTS_INSTRUCTIONS)
    total = sum(len(page) for page in pages)
    numbers = iter(range(1, total + 1))
    parts = [
        tuple(RecoveryPassphrasePart(next(numbers), total, encoded) for encoded in page)
        for page in pages
    ]
    for page, printed in enumerate(parts):
        if not text.fits((part.line_text for part in printed), text.width_mm(page)):
            raise ValueError(
                f"numbered recovery passphrase part exceeds the printable width of page {page + 1}"
            )
    first, *later = parts
    return RecoveryPassphrasePagination(
        inline_meta=replace(
            meta,
            passphrase_lines=tuple(part.line_text for part in first),
            passphrase_label=PASSPHRASE_JSON_PARTS_LABEL,
            passphrase_print_mode=PASSPHRASE_PRINT_MODE_JSON_PARTS,
            passphrase_instructions=PASSPHRASE_PARTS_INSTRUCTIONS,
        ),
        inline_parts=first,
        continuation_pages=tuple(
            RecoveryPassphraseContinuationPage(
                page_index=index,
                total_pages=len(later),
                print_mode=PASSPHRASE_PRINT_MODE_JSON_PARTS,
                parts=printed,
            )
            for index, printed in enumerate(later, start=1)
        ),
    )


@dataclass
class _WrappedWords:
    """A passphrase of words as lines, wrapped to the width of the page that prints them.

    The first page keeps the line ends the passphrase came with where they fit. The pages
    after it wrap the words that are left to their own width.
    """

    text: _Text
    words: Sequence[str]
    given: str
    taken: int = 0
    run: tuple[str, ...] = ()
    run_is_later: bool | None = None
    index: int = 0

    @property
    def done(self) -> bool:
        return self.taken >= len(self.words)

    def peek(self, page: int, position: int) -> _Line | None:
        if self.done:
            return None
        if bool(page) != self.run_is_later:
            left = " ".join(self.words[self.taken :]) if page else self.given
            self.run = self.text.wrapped(left, self.text.width_mm(page))
            self.run_is_later, self.index = bool(page), 0
        return self.text.line(self.taken + 1, self.run[self.index])

    def advance(self) -> None:
        self.taken += len(self.run[self.index].split(" "))
        self.index += 1

    def mark(self) -> object:
        return self.taken, self.run, self.run_is_later, self.index

    def rewind(self, mark: object) -> None:
        assert isinstance(mark, tuple)
        self.taken, self.run, self.run_is_later, self.index = mark


@dataclass
class _Fragments:
    """A passphrase as JSON strings, each as long as a numbered line of its page can be."""

    text: _Text
    passphrase: str
    start: int = 0
    count: int = 0
    end: int = 0

    @property
    def done(self) -> bool:
        return self.start >= len(self.passphrase) and self.count > 0

    def peek(self, page: int, position: int) -> _Line | None:
        if self.done:
            return None
        end = _maximum_fitting_end(
            self.text, self.passphrase, start=self.start, width_mm=self.text.width_mm(page)
        )
        if end <= self.start and self.passphrase:
            raise ValueError(
                "recovery passphrase line cannot fit one encoded character: "
                f"U+{ord(self.passphrase[self.start]):04X}"
            )
        self.end = end
        encoded = json.dumps(self.passphrase[self.start : end], ensure_ascii=True)
        return self.text.line(self.count + 1, encoded)

    def advance(self) -> None:
        self.start = self.end
        self.count += 1
        if self.count > _MAX_PART_COUNT:
            raise ValueError(
                f"recovery passphrase exceeds practical {_MAX_PART_COUNT}-part PDF limit"
            )

    def mark(self) -> object:
        return self.start, self.count

    def rewind(self, mark: object) -> None:
        assert isinstance(mark, tuple)
        self.start, self.count = mark


def _raw_passphrase(meta: RecoveryMeta) -> str:
    if meta.passphrase is not None:
        return meta.passphrase
    return decode_printed_passphrase(
        meta.passphrase_lines,
        print_mode=meta.passphrase_print_mode,
    )


def _maximum_fitting_end(text: _Text, passphrase: str, *, start: int, width_mm: float) -> int:
    low = start + 1
    high = len(passphrase)
    best = start
    while low <= high:
        middle = (low + high) // 2
        encoded = json.dumps(passphrase[start:middle], ensure_ascii=True)
        if text.fits((f"{_PART_NUMBER_RESERVE}{encoded}",), width_mm):
            best = middle
            low = middle + 1
        else:
            high = middle - 1
    return best


__all__ = [
    "PASSPHRASE_LITERAL_INSTRUCTIONS",
    "PASSPHRASE_PARTS_INSTRUCTIONS",
    "PassphraseRoom",
    "RecoveryPassphraseContinuationPage",
    "RecoveryPassphrasePagination",
    "RecoveryPassphrasePart",
    "paginate_recovery_passphrase",
]
