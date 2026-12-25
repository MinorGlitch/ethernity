from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

import ethernity.render.direct_pdf.fallback_layout as fallback_layout_module
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render.direct_pdf.fallback_layout import (
    FallbackCursor,
    FallbackLineEntry,
    FallbackPage,
    FallbackPageEntry,
    FallbackSectionLines,
    build_fallback_summary,
    cut_until_numbers_fit,
    fallback_text,
    largest_line_number,
    printed_sections,
)
from ethernity.render.types import DocumentOrigin, FallbackSection, RenderInputs


def _frame(data: bytes, frame_type: FrameType = FrameType.MAIN_DOCUMENT) -> Frame:
    return Frame(
        version=VERSION,
        frame_type=frame_type,
        doc_id=b"\x42" * DOC_ID_LEN,
        index=0,
        total=1,
        data=data,
    )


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


class TestFallbackText(unittest.TestCase):
    def setUp(self) -> None:
        self.sections = (
            FallbackSection(label="MAIN FRAME", frame=_frame(b"x" * 400)),
            FallbackSection(label="AUTH FRAME", frame=_frame(b"second", FrameType.AUTH)),
        )

    def test_lines_of_different_lengths_lose_and_repeat_no_character(self) -> None:
        text = fallback_text(self.sections, group_size=4)

        page = _one_page(text, (19, 39, 79, 24))

        sections = printed_sections(text, (page,))
        lengths = {len(line) for section in sections for line in section.lines}
        self.assertTrue({19, 39, 79, 24} <= lengths)
        for printed, source in zip(sections, self.sections, strict=True):
            self.assertEqual(
                "".join(line.replace(" ", "") for line in printed.lines),
                encode_zbase32(encode_frame(source.frame)),
            )

    def test_line_takes_whole_groups_that_fit_its_length(self) -> None:
        text = fallback_text(self.sections, group_size=4).after_title()

        line, _ = text.line(22)

        self.assertEqual([len(group) for group in line.text.split(" ")], [4, 4, 4, 4])
        with self.assertRaisesRegex(ValueError, "cannot fit one encoded group"):
            text.line(3)

    def test_each_section_starts_with_its_title_and_numbers_its_lines_from_one(self) -> None:
        text = fallback_text(self.sections, group_size=4)

        page = _one_page(text, (39,))

        titles = [
            (index, placed.entry.title)
            for index, placed in enumerate(page.entries)
            if not isinstance(placed.entry, FallbackLineEntry)
        ]
        self.assertEqual([title for _, title in titles], ["MAIN FRAME", "AUTH FRAME"])
        (_, _), (second, _) = titles
        numbers = [placed.display_line_number for placed in page.entries]
        self.assertEqual(numbers[:second], [None, *range(1, second)])
        self.assertEqual(numbers[second:], [None, *range(1, len(numbers) - second)])
        self.assertEqual(largest_line_number((page,)), second - 1)
        self.assertEqual(largest_line_number(()), 0)

    def test_title_is_given_once_and_a_section_without_a_label_has_none(self) -> None:
        unlabeled = (replace(self.sections[0], label="  "), self.sections[1])
        text = fallback_text(unlabeled, group_size=4)

        self.assertIsNone(text.title)
        _, text = text.line(10_000)
        title = text.title
        assert title is not None
        self.assertEqual((title.section_index, title.title), (1, "AUTH FRAME"))
        self.assertIsNone(text.after_title().title)

    def test_rest_of_the_text_is_what_its_lines_give_one_by_one(self) -> None:
        unlabeled = (replace(self.sections[0], label=None), self.sections[1])
        for sections in (self.sections, unlabeled):
            text = fallback_text(sections, group_size=4)

            for length in (19, 22, 39):
                with self.subTest(titled=sections is self.sections, length=length):
                    one_by_one = tuple(
                        placed.entry for placed in _one_page(text, (length,)).entries
                    )
                    self.assertEqual(text.rest(length), one_by_one)

        _, started = text.line(19)
        self.assertEqual(started.rest(19), text.rest(19)[1:])
        with self.assertRaisesRegex(ValueError, "cannot fit one encoded group"):
            text.rest(3)

    def test_text_is_cut_again_until_no_page_has_a_number_of_more_digits(self) -> None:
        text = fallback_text(self.sections, group_size=4)
        asked: list[dict[int, int]] = []

        def cut(longest):
            asked.append(dict(longest))
            # A page that knows of a number with two digits has shorter lines.
            return _one_page(text, (4 if longest.get(0, 0) >= 10 else 19,))

        page = cut_until_numbers_fit(cut, lambda made: (made,))

        long, short = (largest_line_number((_one_page(text, (n,)),)) for n in (19, 4))
        self.assertEqual((len(str(long)), len(str(short))), (2, 3))
        self.assertEqual(asked, [{}, {0: long}, {0: short}])
        self.assertEqual(page, _one_page(text, (4,)))

    def test_text_whose_numbers_have_room_is_cut_once(self) -> None:
        text = fallback_text(self.sections[1:], group_size=4)
        asked: list[dict[int, int]] = []

        def cut(longest):
            asked.append(dict(longest))
            return _one_page(text, (79,))

        cut_until_numbers_fit(cut, lambda made: (made,))

        self.assertEqual(asked, [{}])

    def test_text_refuses_more_lines_than_the_format_allows(self) -> None:
        text = fallback_text(self.sections, group_size=4).after_title()
        _, text = text.line(19)

        with mock.patch.object(fallback_layout_module, "MAX_FALLBACK_LINES", 1):
            with self.assertRaisesRegex(ValueError, "fallback text exceeds line_count"):
                text.line(19)

    def test_text_refuses_a_line_after_its_end_and_impossible_inputs(self) -> None:
        text = fallback_text(self.sections[1:], group_size=4)
        _, text = text.line(10_000)

        self.assertTrue(text.done)
        with self.assertRaisesRegex(ValueError, "no line left"):
            text.line(19)
        with self.assertRaisesRegex(ValueError, "no fallback sections"):
            fallback_text((), group_size=4)
        with self.assertRaisesRegex(ValueError, "group size must be a positive integer"):
            fallback_text(self.sections, group_size=0)


class TestFallbackSummaryValidation(unittest.TestCase):
    def _fixture(
        self,
    ) -> tuple[
        RenderInputs,
        tuple[FallbackSectionLines, ...],
        tuple[FallbackPage, ...],
    ]:
        frame = replace(_frame(b"fallback summary integrity" * 8), doc_id=b"\x51" * DOC_ID_LEN)
        source_sections = (FallbackSection(label="MAIN FRAME", frame=frame),)
        inputs = RenderInputs(
            frames=(frame,),
            output_path="fallback-summary.pdf",
            context={},
            doc_type="recovery",
            origin=DocumentOrigin(kind="root_backup"),
            design_name="archive",
            render_qr=False,
            render_fallback=True,
            fallback_sections=source_sections,
        )
        text = fallback_text(source_sections, group_size=4)
        pages = (_one_page(text, (79,)),)
        return inputs, printed_sections(text, pages), pages

    def test_build_fallback_summary_accepts_exact_page_entries(self) -> None:
        inputs, sections, pages = self._fixture()

        summary = build_fallback_summary(inputs, sections, pages)

        self.assertTrue(summary.fully_consumed)
        self.assertEqual(summary.consumed_section_count, 1)
        self.assertEqual(
            summary.emitted_fallback_lines,
            tuple(line for section in sections for line in section.lines),
        )

    def test_build_fallback_summary_rejects_omitted_entry(self) -> None:
        inputs, sections, pages = self._fixture()
        incomplete = (replace(pages[0], entries=pages[0].entries[:-1]),)

        with self.assertRaisesRegex(ValueError, "exactly consume section entries"):
            build_fallback_summary(inputs, sections, incomplete)

    def test_build_fallback_summary_rejects_duplicated_entry(self) -> None:
        inputs, sections, pages = self._fixture()
        duplicated = (
            replace(
                pages[0],
                entries=(*pages[0].entries, pages[0].entries[-1]),
            ),
        )

        with self.assertRaisesRegex(ValueError, "exactly consume section entries"):
            build_fallback_summary(inputs, sections, duplicated)

    def test_build_fallback_summary_rejects_mismatched_entry(self) -> None:
        inputs, sections, pages = self._fixture()
        final_page_entry = pages[0].entries[-1]
        self.assertIsInstance(final_page_entry.entry, FallbackLineEntry)
        assert isinstance(final_page_entry.entry, FallbackLineEntry)
        mismatched_entry = replace(
            final_page_entry,
            entry=replace(
                final_page_entry.entry,
                text=f"{final_page_entry.entry.text}y",
            ),
        )
        mismatched = (
            replace(
                pages[0],
                entries=(*pages[0].entries[:-1], mismatched_entry),
            ),
        )

        with self.assertRaisesRegex(ValueError, "exactly consume section entries"):
            build_fallback_summary(inputs, sections, mismatched)

    def test_build_fallback_summary_rejects_nonsequential_display_numbers(self) -> None:
        inputs, sections, pages = self._fixture()
        first_line_index = next(
            index
            for index, page_entry in enumerate(pages[0].entries)
            if isinstance(page_entry.entry, FallbackLineEntry)
        )
        misnumbered_entry = replace(
            pages[0].entries[first_line_index],
            display_line_number=2,
        )
        misnumbered = (
            replace(
                pages[0],
                entries=(
                    *pages[0].entries[:first_line_index],
                    misnumbered_entry,
                    *pages[0].entries[first_line_index + 1 :],
                ),
            ),
        )

        with self.assertRaisesRegex(ValueError, "display numbers are not sequential"):
            build_fallback_summary(inputs, sections, misnumbered)


if __name__ == "__main__":
    unittest.main()
