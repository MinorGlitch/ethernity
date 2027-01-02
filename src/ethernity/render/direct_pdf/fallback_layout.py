"""Fallback text as content: encoded sections, numbered lines, and the check that none is lost.

The lines are cut as a page asks for them, so this module decides what a line says and how
it is numbered. The layout decides how long a line of a page is and which page takes it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TypeVar

from ethernity.core.bounds import MAX_FALLBACK_LINES
from ethernity.encoding.framing import Frame, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.checks import frame_digest
from ethernity.render.fallback_text import fallback_section_title
from ethernity.render.types import (
    FallbackSection,
    FallbackSummary,
    RenderInputs,
)


@dataclass(frozen=True)
class FallbackSectionLines:
    """Encoded fallback lines for one source frame."""

    section_index: int
    title: str | None
    lines: tuple[str, ...]
    frame: Frame


@dataclass(frozen=True)
class FallbackTitleEntry:
    """One fallback section title entry."""

    section_index: int
    title: str


@dataclass(frozen=True)
class FallbackLineEntry:
    """One numbered fallback line entry."""

    section_index: int
    line_number: int
    text: str


FallbackEntry = FallbackTitleEntry | FallbackLineEntry


@dataclass(frozen=True)
class FallbackPageEntry:
    """One fallback entry placed on a page row."""

    entry: FallbackEntry
    row_index: int
    display_line_number: int | None
    column_index: int = 0


@dataclass(frozen=True)
class FallbackPage:
    """One page of fallback entries."""

    page_number: int
    entries: tuple[FallbackPageEntry, ...]


@dataclass(frozen=True)
class _EncodedFallbackSection:
    frame: Frame
    title: str | None
    encoded: str


def fallback_entries(sections: Sequence[FallbackSectionLines]) -> tuple[FallbackEntry, ...]:
    """Flatten fallback section titles and lines into page entries."""

    entries: list[FallbackEntry] = []
    for section in sections:
        if section.title:
            entries.append(
                FallbackTitleEntry(section_index=section.section_index, title=section.title)
            )
        for line_number, line in enumerate(section.lines, start=1):
            entries.append(
                FallbackLineEntry(
                    section_index=section.section_index,
                    line_number=line_number,
                    text=line,
                )
            )
    return tuple(entries)


@dataclass(frozen=True)
class FallbackCursor:
    """A place in the fallback text: the section that is printed and how far it has come.

    Every line is cut when it is asked for, as long as the page that asks prints it, so pages
    of different widths neither repeat nor drop a character.
    """

    sections: tuple[_EncodedFallbackSection, ...]
    group_size: int
    section_index: int = 0
    offset: int = 0
    line_number: int = 0
    started: bool = False

    @property
    def done(self) -> bool:
        return self.section_index >= len(self.sections)

    @property
    def title(self) -> FallbackTitleEntry | None:
        """Return the title that the section starts with, until it is taken."""
        if self.done or self.started:
            return None
        title = self.sections[self.section_index].title
        return FallbackTitleEntry(self.section_index, title) if title else None

    def after_title(self) -> FallbackCursor:
        return replace(self, started=True)

    def line(self, line_length: int) -> tuple[FallbackLineEntry, FallbackCursor]:
        """Return the next line, at most this long with its spaces, and the place after it."""
        if self.done:
            raise ValueError("fallback text has no line left")
        size = _encoded_chars_per_grouped_line(group_size=self.group_size, line_length=line_length)
        encoded = self.sections[self.section_index].encoded
        chunk = encoded[self.offset : self.offset + size]
        text = _grouped_payload_line(chunk, self.group_size, self.line_number)
        entry = FallbackLineEntry(self.section_index, self.line_number + 1, text)
        offset = self.offset + len(chunk)
        if offset >= len(encoded):
            following = replace(
                self, section_index=self.section_index + 1, offset=0, line_number=0, started=False
            )
            return entry, following
        return entry, replace(self, offset=offset, line_number=entry.line_number, started=True)

    def rest(self, line_length: int) -> tuple[FallbackEntry, ...]:
        """Return all that is left, each title and each line, with lines of one length."""
        text = self
        entries: list[FallbackEntry] = []
        while not text.done:
            title = text.title
            if title is not None:
                entries.append(title)
                text = text.after_title()
            line, text = text.line(line_length)
            entries.append(line)
        return tuple(entries)


def fallback_text(sections: Sequence[FallbackSection], *, group_size: int) -> FallbackCursor:
    """Return the start of the fallback text of a document."""
    if not sections:
        raise ValueError("direct renderer has no fallback sections to render")
    if type(group_size) is not int or group_size <= 0:
        raise ValueError("fallback group size must be a positive integer")
    return FallbackCursor(
        tuple(
            _EncodedFallbackSection(
                frame=section.frame,
                title=fallback_section_title(section.label),
                encoded=encode_zbase32(encode_frame(section.frame)),
            )
            for section in sections
        ),
        group_size,
    )


def printed_sections(
    text: FallbackCursor, pages: Sequence[FallbackPage]
) -> tuple[FallbackSectionLines, ...]:
    """Return each section of the text with the lines that the pages print for it."""
    lines: list[list[str]] = [[] for _ in text.sections]
    for page in pages:
        for placed in page.entries:
            if isinstance(placed.entry, FallbackLineEntry):
                lines[placed.entry.section_index].append(placed.entry.text)
    return tuple(
        FallbackSectionLines(index, section.title, tuple(lines[index]), section.frame)
        for index, section in enumerate(text.sections)
    )


def _grouped_payload_line(chunk: str, group_size: int, section_line_number: int) -> str:
    if not chunk:
        raise ValueError("fallback section produced no encoded payload characters")
    if section_line_number >= MAX_FALLBACK_LINES:
        raise ValueError("fallback text exceeds line_count")
    return " ".join(chunk[index : index + group_size] for index in range(0, len(chunk), group_size))


def largest_line_number(pages: Sequence[FallbackPage]) -> int:
    """Return the largest number that the pages print before a line, or zero."""
    return max(
        (
            page_entry.display_line_number or 0
            for page in pages
            for page_entry in page.entries
            if isinstance(page_entry.entry, FallbackLineEntry)
        ),
        default=0,
    )


Cut = TypeVar("Cut")


def cut_until_numbers_fit(
    cut: Callable[[Mapping[int, int]], Cut],
    printed: Callable[[Cut], Sequence[FallbackPage]],
) -> Cut:
    """Cut the text again and again until every page has room for its longest number.

    The column of numbers of a page is as wide as its longest number, and its words take
    the rest: a page with longer numbers has shorter lines. Shorter lines are more lines,
    so ``cut`` is asked again with the longest number known of each page, counted from
    zero, until ``printed`` shows no page with a number of more digits. The number of a
    page is never made shorter again, which ends the cutting.
    """
    longest: dict[int, int] = {}
    while True:
        made = cut(dict(longest))
        grown = {
            page: number
            for page, shown in enumerate(printed(made))
            if _digits(number := largest_line_number((shown,))) > _digits(longest.get(page, 0))
        }
        if not grown:
            return made
        longest.update(grown)


def _digits(number: int) -> int:
    """Return how many digits a number has: what the width of its column depends on."""
    return len(str(number))


def _encoded_chars_per_grouped_line(*, group_size: int, line_length: int) -> int:
    group_count = (line_length + 1) // (group_size + 1)
    if group_count <= 0:
        raise ValueError("fallback line cannot fit one encoded group")
    return group_count * group_size


def build_fallback_summary(
    inputs: RenderInputs,
    sections: Sequence[FallbackSectionLines],
    pages: Sequence[FallbackPage],
) -> FallbackSummary:
    """Build a render fallback layout from placed fallback pages."""

    _validate_complete_fallback_pages(inputs, sections, pages)
    emitted_lines = tuple(
        page_entry.entry.text
        for page in pages
        for page_entry in page.entries
        if isinstance(page_entry.entry, FallbackLineEntry)
    )
    emitted_section_chunks = {
        (page.page_number, page_entry.entry.section_index)
        for page in pages
        for page_entry in page.entries
        if isinstance(page_entry.entry, FallbackLineEntry)
    }
    return FallbackSummary(
        section_frame_digests=tuple(
            frame_digest(section.frame) for section in inputs.fallback_sections or ()
        ),
        section_titles=tuple(section.title for section in sections if section.title),
        expected_section_count=len(sections),
        emitted_block_count=len(emitted_section_chunks),
        emitted_line_count=len(emitted_lines),
        consumed_section_count=len(sections),
        fully_consumed=True,
        emitted_fallback_lines=emitted_lines,
    )


def _validate_complete_fallback_pages(
    inputs: RenderInputs,
    sections: Sequence[FallbackSectionLines],
    pages: Sequence[FallbackPage],
) -> None:
    """Require layout inputs to exactly represent every source section and entry."""

    source_sections = tuple(inputs.fallback_sections or ())
    resolved_sections = tuple(sections)
    if not source_sections:
        raise ValueError("fallback layout requires at least one source section")
    if len(resolved_sections) != len(source_sections):
        raise ValueError("fallback layout section count does not match render inputs")

    _validate_fallback_section_fidelity(resolved_sections, source_sections)
    resolved_pages = tuple(pages)
    if not resolved_pages:
        raise ValueError("fallback layout requires at least one populated page")
    if any(not page.entries for page in resolved_pages):
        raise ValueError("fallback layout pages cannot be empty")
    if tuple(page.page_number for page in resolved_pages) != tuple(
        range(1, len(resolved_pages) + 1)
    ):
        raise ValueError("fallback layout page numbers must be contiguous and ordered")

    expected_entries = fallback_entries(resolved_sections)
    emitted_entries = tuple(
        page_entry.entry for page in resolved_pages for page_entry in page.entries
    )
    if emitted_entries != expected_entries:
        raise ValueError("fallback layout pages do not exactly consume section entries")

    _validate_fallback_display_numbers(resolved_pages)


def _validate_fallback_display_numbers(resolved_pages: Sequence[FallbackPage]) -> None:
    for page in resolved_pages:
        for page_entry in page.entries:
            expected_display_number = (
                page_entry.entry.line_number
                if isinstance(page_entry.entry, FallbackLineEntry)
                else None
            )
            if page_entry.display_line_number != expected_display_number:
                raise ValueError("fallback layout page display numbers are not sequential")


def _validate_fallback_section_fidelity(
    resolved_sections: Sequence[FallbackSectionLines], source_sections: Sequence[FallbackSection]
) -> None:
    for index, (resolved, source) in enumerate(
        zip(resolved_sections, source_sections, strict=True)
    ):
        if resolved.section_index != index:
            raise ValueError("fallback layout section indexes must be contiguous and ordered")
        if encode_frame(resolved.frame) != encode_frame(source.frame):
            raise ValueError(
                f"fallback layout section {index + 1} frame does not match render inputs"
            )
        if resolved.title != fallback_section_title(source.label):
            raise ValueError(
                f"fallback layout section {index + 1} title does not match render inputs"
            )
        emitted_encoded = "".join(
            character.lower()
            for line in resolved.lines
            for character in line
            if not character.isspace() and character != "-"
        )
        expected_encoded = encode_zbase32(encode_frame(source.frame))
        if emitted_encoded != expected_encoded:
            raise ValueError(
                f"fallback layout section {index + 1} lines do not encode its source frame"
            )


__all__ = [
    "FallbackCursor",
    "FallbackEntry",
    "FallbackLineEntry",
    "FallbackPage",
    "FallbackPageEntry",
    "FallbackSectionLines",
    "FallbackTitleEntry",
    "build_fallback_summary",
    "cut_until_numbers_fit",
    "fallback_entries",
    "fallback_text",
    "largest_line_number",
    "printed_sections",
]
