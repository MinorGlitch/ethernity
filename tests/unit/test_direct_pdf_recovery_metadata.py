import unittest

from ethernity.render.direct_pdf import flow
from ethernity.render.direct_pdf.recovery_metadata import (
    PASSPHRASE_LITERAL_INSTRUCTIONS,
    PassphraseRoom,
    paginate_recovery_passphrase,
)
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.direct_pdf.text_fit import TextFitPolicy, fit_text_to_width
from ethernity.render.direct_pdf.types import TextStyle
from ethernity.render.recovery_meta import build_recovery_meta


class TestDirectPdfRecoveryMetadata(unittest.TestCase):
    def setUp(self) -> None:
        self.surface = FpdfSurface(page_width_mm=210.0, page_height_mm=297.0)
        self.style = TextStyle(family="Helvetica", size_pt=8.0)
        self.line_height = self.surface.line_height(self.style, multiplier=1.15)

    def paginate(self, passphrase, first, later):
        """Cut a passphrase for a first room and a later one, each (width, height)."""
        meta = build_recovery_meta(
            passphrase=passphrase,
            quorum_threshold=None,
            quorum_shares=None,
            signing_pub=None,
        )
        room = PassphraseRoom(flow.Size(*first), flow.Size(*later), self.style, self.style)
        return meta, paginate_recovery_passphrase(self.surface, meta, room)

    def fits(self, lines, width):
        return all(self.surface.measure_text_width(line, self.style) <= width for line in lines)

    def test_normal_24_words_stay_in_the_original_four_lines(self) -> None:
        passphrase = " ".join(f"word{index:02d}" for index in range(24))

        meta, pagination = self.paginate(passphrase, (100.0, 20.0), (100.0, 180.0))

        self.assertFalse(pagination.uses_json_parts)
        self.assertFalse(pagination.continuation_pages)
        self.assertEqual(pagination.inline_meta.passphrase_lines, meta.passphrase_lines)
        self.assertEqual(pagination.decoded_passphrase(), passphrase)

    def test_long_exact_value_round_trips_across_multiple_pages(self) -> None:
        passphrase = ("alpha  beta\tgamma\n" + "p\u00e4ss-") * 120

        _, pagination = self.paginate(passphrase, (58.0, 24.0), (58.0, 15.0))

        self.assertTrue(pagination.uses_json_parts)
        self.assertGreater(len(pagination.continuation_pages), 1)
        self.assertEqual(pagination.decoded_passphrase(), passphrase)
        self.assertEqual(
            [part.part_number for part in pagination.all_parts],
            list(range(1, len(pagination.all_parts) + 1)),
        )
        self.assertTrue(self.fits((part.line_text for part in pagination.all_parts), 58.0))

    def test_each_page_holds_the_lines_its_room_has_height_for(self) -> None:
        passphrase = " ".join(f"word{index:03d}" for index in range(100))
        later_lines = 4

        _, pagination = self.paginate(
            passphrase, (45.0, 24.0), (45.0, later_lines * self.line_height + 0.01)
        )

        pages = pagination.continuation_pages
        self.assertGreater(len(pages), 2)
        self.assertEqual({len(page.lines) for page in pages[:-1]}, {later_lines})
        self.assertLessEqual(len(pages[-1].lines), later_lines)
        self.assertEqual([page.page_index for page in pages], list(range(1, len(pages) + 1)))
        self.assertEqual({page.total_pages for page in pages}, {len(pages)})

    def test_room_without_height_for_a_line_is_refused(self) -> None:
        with self.assertRaisesRegex(
            ValueError, "passphrase: page 1 has no room for passphrase-line-1"
        ):
            self.paginate("alpha bravo", (100.0, 0.1), (100.0, 180.0))
        with self.assertRaisesRegex(
            ValueError, "passphrase: a page of its own has no room for a line"
        ):
            self.paginate("x" * 512, (100.0, 20.0), (100.0, 0.1))

    def test_one_line_of_room_is_refused_when_longer_text_needs_guidance(self) -> None:
        cases = (
            " ".join(f"word{index:03d}" for index in range(100)),
            "alpha\tbeta" * 80,
        )
        for passphrase in cases:
            with self.subTest(passphrase=passphrase[:20]):
                with self.assertRaisesRegex(
                    ValueError,
                    "passphrase under its guidance: page 1 has no room for passphrase-line-1",
                ):
                    self.paginate(passphrase, (58.0, self.line_height), (58.0, 180.0))

    def test_narrow_wrapped_guidance_is_measured_before_allocating_value_lines(self) -> None:
        passphrase = " ".join(f"word{index:03d}" for index in range(100))
        guidance = fit_text_to_width(
            self.surface,
            PASSPHRASE_LITERAL_INSTRUCTIONS,
            self.style,
            max_width_mm=42.0,
            policy=TextFitPolicy.WRAP,
            line_height_multiplier=1.15,
        )

        _, pagination = self.paginate(passphrase, (42.0, 24.0), (42.0, 30.0))

        self.assertGreater(len(guidance.lines), 1)
        under = 24.0 - guidance.height_mm - 1.0
        self.assertEqual(
            len(pagination.inline_meta.passphrase_lines), int(under / self.line_height)
        )
        self.assertTrue(pagination.continuation_pages)
        self.assertEqual(pagination.decoded_passphrase(), passphrase)

    def test_inline_and_continuation_parts_use_their_own_measured_widths(self) -> None:
        passphrase = ("alpha  beta\tgamma\np\u00e4ss-") * 120

        _, pagination = self.paginate(passphrase, (45.0, 24.0), (90.0, 60.0))

        self.assertTrue(pagination.inline_parts)
        self.assertTrue(pagination.continuation_pages)
        self.assertTrue(self.fits((part.line_text for part in pagination.inline_parts), 45.0))
        later = [part.line_text for page in pagination.continuation_pages for part in page.parts]
        self.assertTrue(self.fits(later, 90.0))
        self.assertFalse(self.fits(later, 45.0))
        self.assertEqual(pagination.decoded_passphrase(), passphrase)

    def test_literal_continuation_reflows_to_its_own_measured_width(self) -> None:
        passphrase = " ".join(f"word{index:03d}" for index in range(100))

        _, pagination = self.paginate(passphrase, (45.0, 24.0), (90.0, 60.0))

        self.assertTrue(pagination.uses_literal_continuation)
        self.assertTrue(self.fits(pagination.inline_meta.passphrase_lines, 45.0))
        later = [line for page in pagination.continuation_pages for line in page.literal_lines]
        self.assertTrue(self.fits(later, 90.0))
        self.assertFalse(self.fits(later, 45.0))
        self.assertEqual(pagination.decoded_passphrase(), passphrase)

    def test_character_wider_than_a_line_is_refused_by_name(self) -> None:
        with self.assertRaisesRegex(ValueError, "cannot fit one encoded character: U\\+0009"):
            self.paginate("\t" * 40, (12.0, 40.0), (12.0, 60.0))


if __name__ == "__main__":
    unittest.main()
