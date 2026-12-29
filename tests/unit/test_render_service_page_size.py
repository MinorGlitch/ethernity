from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from ethernity.config import AppConfig
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.page_sizes import PaperSize
from ethernity.qr.codec import QrConfig
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, RenderInputs
from tests.support.samples import A4, A5, LETTER


def _service(*, paper_size: str = "Letter") -> RenderService:
    config = SimpleNamespace(
        paper_size=paper_size,
        design_name="archive",
        qr_config=QrConfig(),
    )
    return RenderService(config=cast(AppConfig, cast(Any, config)))


def _frame() -> Frame:
    return Frame(
        version=VERSION,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=b"\x42" * DOC_ID_LEN,
        index=0,
        total=1,
        data=b"typed-page-size",
    )


def _inputs(context: dict[str, object], page_size: PaperSize | None = None) -> RenderInputs:
    return RenderInputs(
        frames=(),
        output_path="ignored.pdf",
        context=context,
        doc_type="main",
        origin=DocumentOrigin(kind="root_backup"),
        page_size=page_size,
        render_qr=False,
        render_fallback=False,
    )


class TestRenderServicePageSize(unittest.TestCase):
    def test_render_inputs_carry_one_typed_normalized_page_size(self) -> None:
        inputs = _service().qr_inputs(
            (_frame(),),
            Path("ignored.pdf"),
            origin=DocumentOrigin(kind="root_backup"),
        )

        assert inputs.page_size is not None
        self.assertEqual(inputs.page_size.name, "LETTER")
        self.assertEqual(inputs.page_size.display_name, "Letter")
        self.assertEqual(inputs.context["paper_size"], "LETTER")
        self.assertAlmostEqual(inputs.page_size.width_mm, 215.9)
        self.assertAlmostEqual(inputs.page_size.height_mm, 279.4)

    def test_render_context_cannot_override_configured_page_size(self) -> None:
        with self.assertRaisesRegex(ValueError, "cannot override configured paper size"):
            _service().base_context({"paper_size": "A4"})

    def test_same_page_name_in_different_case_is_normalized(self) -> None:
        context = _service().base_context({"paper_size": " letter "})

        self.assertEqual(context["paper_size"], "LETTER")

    def test_page_size_cannot_be_another_paper_than_the_context_names(self) -> None:
        with self.assertRaisesRegex(ValueError, "conflicts with context paper_size: 'A5' != 'A4'"):
            _inputs({"paper_size": "A4"}, A5)

    def test_page_size_needs_no_name_in_the_context(self) -> None:
        inputs = _inputs({}, A5)

        self.assertIs(inputs.page_size, A5)
        self.assertEqual(inputs.context["paper_size"], "A5")

    def test_paper_named_only_in_the_context_is_the_registered_one(self) -> None:
        for named, paper in ((" letter ", LETTER), ("a5", A5), ("A4", A4), ("", A4), (None, A4)):
            with self.subTest(named=named):
                inputs = _inputs({"paper_size": named})

                self.assertIs(inputs.page_size, paper)
                self.assertEqual(inputs.context["paper_size"], paper.name)

        with self.assertRaisesRegex(ValueError, "registered paper sizes: A4, LETTER, A5"):
            _inputs({"paper_size": "LEGAL"})


if __name__ == "__main__":
    unittest.main()
