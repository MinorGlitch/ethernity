from __future__ import annotations

import unittest

from ethernity.encoding.framing import DOC_ID_LEN, Frame, FrameType
from ethernity.render.direct_pdf.page_geometry import (
    PageGeometry,
    page_geometry,
    registered_paper_sizes,
    resolve_page_geometry,
)
from ethernity.render.types import DocumentOrigin, RenderInputs


def _inputs(paper_size: str) -> RenderInputs:
    frame = Frame(
        version=1,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=b"\x42" * DOC_ID_LEN,
        index=0,
        total=1,
        data=b"page-geometry",
    )
    return RenderInputs(
        frames=(frame,),
        output_path="ignored.pdf",
        context={"paper_size": paper_size},
        doc_type="main",
        origin=DocumentOrigin(kind="root_backup"),
        render_qr=True,
        render_fallback=False,
    )


class TestDirectPdfPageGeometry(unittest.TestCase):
    def test_page_geometry_rejects_undeclared_landscape_orientation(self) -> None:
        with self.assertRaisesRegex(ValueError, "portrait orientation"):
            PageGeometry("LANDSCAPE", 297.0, 210.0)

    def test_registered_geometry_is_case_insensitive(self) -> None:
        geometry = page_geometry("Letter")

        self.assertEqual(geometry.paper_size, "LETTER")
        self.assertAlmostEqual(geometry.width_mm, 215.9)
        self.assertAlmostEqual(geometry.height_mm, 279.4)

    def test_default_resolution_accepts_every_registered_size(self) -> None:
        self.assertEqual(registered_paper_sizes(), frozenset({"a4", "letter", "a5"}))

        for paper_size in registered_paper_sizes():
            with self.subTest(paper_size=paper_size):
                self.assertEqual(
                    resolve_page_geometry(_inputs(paper_size)), page_geometry(paper_size)
                )

    def test_unknown_size_reports_the_central_registry(self) -> None:
        with self.assertRaisesRegex(ValueError, "registered paper sizes: A4, LETTER, A5"):
            page_geometry("TABLOID")


if __name__ == "__main__":
    unittest.main()
