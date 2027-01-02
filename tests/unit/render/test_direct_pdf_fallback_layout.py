from __future__ import annotations

from dataclasses import replace
from unittest import mock

import pytest

import ethernity.render.direct_pdf.fallback_layout as fallback_layout_module
from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.direct_pdf.fallback_layout import (
    FallbackCursor,
    FallbackLineEntry,
    FallbackPage,
    FallbackPageEntry,
    build_fallback_summary,
    fallback_text,
    largest_line_number,
    printed_sections,
)
from ethernity.render.types import FallbackSection
from tests.support import backups
from tests.support.documents import document


def _frame(data: bytes, frame_type: FrameType = FrameType.MAIN_DOCUMENT) -> Frame:
    return backups.frame(data, frame_type=frame_type, doc_id=b"\x42" * DOC_ID_LEN)


def _one_page(text: FallbackCursor, lengths: tuple[int, ...]) -> FallbackPage:
    """Print the whole text on one page, each line as long as the next length in turn."""
    entries: list[FallbackPageEntry] = []
    while not text.done:
        title = text.title
        if title is not None:
            entries.append(FallbackPageEntry(title, len(entries), None))
            text = text.after_title()
        line, text = text.line(lengths[len(entries) % len(lengths)])
        entries.append(FallbackPageEntry(line, len(entries), line.line_number))
    return FallbackPage(1, tuple(entries))


@pytest.fixture
def sections():
    return (
        FallbackSection(label="MAIN FRAME", frame=_frame(b"x" * 400)),
        FallbackSection(label="AUTH FRAME", frame=_frame(b"second", FrameType.AUTH)),
    )


def test_lines_of_different_lengths_lose_and_repeat_no_character(sections) -> None:
    text = fallback_text(sections, group_size=4)

    page = _one_page(text, (19, 39, 79, 24))

    result = printed_sections(text, (page,))
    lengths = {len(line) for section in result for line in section.lines}
    assert {19, 39, 79, 24} <= lengths
    for printed, source in zip(result, sections, strict=True):
        assert printed.title == source.label
        assert printed.frame == source.frame
        assert "".join(line.replace(" ", "") for line in printed.lines) == encode_zbase32(
            encode_frame(source.frame)
        )


def test_line_takes_whole_groups_that_fit_its_length(sections) -> None:
    text = fallback_text(sections, group_size=4).after_title()

    line, _ = text.line(22)

    assert [len(group) for group in line.text.split(" ")] == [4, 4, 4, 4]
    with pytest.raises(ValueError, match="cannot fit one encoded group"):
        text.line(3)


def test_each_section_starts_with_its_title_and_numbers_its_lines_from_one(sections) -> None:
    text = fallback_text(sections, group_size=4)

    page = _one_page(text, (39,))

    titles = [
        (index, placed.entry.title)
        for index, placed in enumerate(page.entries)
        if not isinstance(placed.entry, FallbackLineEntry)
    ]
    assert [title for _, title in titles] == ["MAIN FRAME", "AUTH FRAME"]
    (_, _), (second, _) = titles
    numbers = [placed.display_line_number for placed in page.entries]
    assert numbers[:second] == [None, *range(1, second)]
    assert numbers[second:] == [None, *range(1, len(numbers) - second)]
    assert largest_line_number((page,)) == second - 1
    assert largest_line_number(()) == 0


def test_title_is_given_once_and_a_section_without_a_label_has_none(sections) -> None:
    unlabeled = (replace(sections[0], label="  "), sections[1])
    text = fallback_text(unlabeled, group_size=4)

    assert text.title is None
    _, text = text.line(10_000)
    title = text.title
    assert title is not None
    assert (title.section_index, title.title) == (1, "AUTH FRAME")
    assert text.after_title().title is None


def test_text_refuses_more_lines_than_the_format_allows(sections) -> None:
    text = fallback_text(sections, group_size=4).after_title()

    with mock.patch.object(fallback_layout_module, "MAX_FALLBACK_LINES", 1):
        _, text = text.line(19)
        with pytest.raises(ValueError, match="fallback text exceeds line_count"):
            text.line(19)


def test_text_refuses_a_line_after_its_end_and_impossible_inputs(sections) -> None:
    text = fallback_text(sections[1:], group_size=4)
    _, text = text.line(10_000)

    assert text.done
    with pytest.raises(ValueError, match="no line left"):
        text.line(19)
    with pytest.raises(ValueError, match="no fallback sections"):
        fallback_text((), group_size=4)
    with pytest.raises(ValueError, match="group size must be a positive integer"):
        fallback_text(sections, group_size=0)


def test_the_fallback_summary_accounts_for_each_line_exactly_once(tmp_path, subtests):
    inputs = document(tmp_path, "archive", "recovery")
    text = fallback_text(inputs.fallback_sections, group_size=4)
    page = _one_page(text, (79,))
    sections = printed_sections(text, (page,))
    summary = build_fallback_summary(inputs, sections, (page,))
    assert summary.fully_consumed and summary.consumed_section_count == 1
    assert summary.emitted_fallback_lines == tuple(
        line for section in sections for line in section.lines
    )

    entries = page.entries
    last = entries[-1]
    assert isinstance(last.entry, FallbackLineEntry)
    changed = replace(last, entry=replace(last.entry, text=last.entry.text + "y"))
    for fault, incorrect in (
        ("omitted", entries[:-1]),
        ("duplicated", (*entries, last)),
        ("altered", (*entries[:-1], changed)),
    ):
        with (
            subtests.test(fault=fault),
            pytest.raises(ValueError, match="exactly consume section entries"),
        ):
            build_fallback_summary(inputs, sections, (replace(page, entries=incorrect),))

    # The pages and their summary can agree while both differ from the source frame.
    altered = (replace(page, entries=(*entries[:-1], changed)),)
    with pytest.raises(ValueError, match="lines do not encode its source frame"):
        build_fallback_summary(inputs, printed_sections(text, altered), altered)

    title, first, *rest = entries
    assert first.display_line_number == 1
    misnumbered = replace(page, entries=(title, replace(first, display_line_number=2), *rest))
    with pytest.raises(ValueError, match="display numbers are not sequential"):
        build_fallback_summary(inputs, sections, (misnumbered,))
