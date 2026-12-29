import unittest
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.page_sizes import PaperSize
from ethernity.render.backend_dispatch import (
    plan_document_summary,
    plan_page_elements,
    plan_qr_pages,
    render_frames_to_pdf,
)
from ethernity.render.designs import list_design_definitions
from ethernity.render.doc_types import (
    DOC_TYPE_KIT,
    DOC_TYPE_KIT_INDEX,
    DOC_TYPE_MAIN,
    DOC_TYPE_RECOVERY,
    DOC_TYPE_SHARD,
    DOC_TYPE_SIGNING_KEY_SHARD,
)
from ethernity.render.types import DocumentOrigin, RenderInputs
from tests.support.documents import inputs_for
from tests.support.samples import A4, A5, LETTER

# A design whose smallest page is 200 x 270 mm.
SEAL = str(Path(__file__).parents[1] / "fixtures/render/sample-designs/seal")


def _frame(frame_type: FrameType, *, data: bytes) -> Frame:
    return Frame(
        version=VERSION,
        frame_type=frame_type,
        doc_id=b"\x88" * DOC_ID_LEN,
        index=0,
        total=1,
        data=data,
    )


class TestRenderBackendDispatch(unittest.TestCase):
    def test_direct_backend_registry_declares_supported_design_document_routes(self) -> None:
        expected_default_doc_types = {
            DOC_TYPE_KIT,
            DOC_TYPE_MAIN,
            DOC_TYPE_RECOVERY,
            DOC_TYPE_SHARD,
            DOC_TYPE_SIGNING_KEY_SHARD,
        }
        expected_doc_types_by_design = {
            "archive": expected_default_doc_types,
            "forge": expected_default_doc_types | {DOC_TYPE_KIT_INDEX},
            "ledger": expected_default_doc_types,
            "maritime": expected_default_doc_types,
            "sentinel": expected_default_doc_types | {DOC_TYPE_KIT_INDEX},
        }

        self.assertEqual(set(list_design_definitions()), set(expected_doc_types_by_design))
        for design_name, expected_doc_types in expected_doc_types_by_design.items():
            design = list_design_definitions()[design_name]
            self.assertEqual(design.name, design_name)
            self.assertEqual(set(design.documents), expected_doc_types)

    def test_main_document_requires_qr_rendering(self) -> None:
        with TemporaryDirectory() as tmp:
            frame = _frame(FrameType.MAIN_DOCUMENT, data=b"main")
            inputs = RenderInputs(
                frames=(frame,),
                output_path=Path(tmp) / "main.pdf",
                context={"paper_size": "A4"},
                doc_type=DOC_TYPE_MAIN,
                origin=DocumentOrigin(kind="root_backup"),
                render_qr=False,
                render_fallback=False,
            )

            with self.assertRaisesRegex(ValueError, "requires QR rendering"):
                render_frames_to_pdf(inputs)

    def test_every_way_to_a_page_refuses_a_paper_that_is_not_registered(self) -> None:
        def inputs(paper: PaperSize) -> RenderInputs:
            return RenderInputs(
                frames=(_frame(FrameType.MAIN_DOCUMENT, data=b"main"),),
                output_path="ignored.pdf",
                context={},
                page_size=paper,
                doc_type=DOC_TYPE_MAIN,
                origin=DocumentOrigin(kind="root_backup"),
                render_fallback=False,
            )

        ways = {
            "inputs": inputs,
            "codes": lambda paper: plan_qr_pages("sentinel", paper, "main"),
            "elements": lambda paper: plan_page_elements("sentinel", paper, "main"),
        }
        refused = {
            "LEGAL (215.900x355.600 mm)": PaperSize("LEGAL", "Legal", 215.9, 355.6, unit="in"),
            "A4 (190.000x260.000 mm)": PaperSize("A4", "A4", 190.0, 260.0),
            # It has the size of the registered paper, but it is not sold in inches.
            "LETTER (215.900x279.400 mm)": PaperSize("LETTER", "Letter", 215.9, 279.4),
        }
        for (way, ask), (named, paper) in product(ways.items(), refused.items()):
            with self.subTest(way=way, paper=named):
                with self.assertRaises(ValueError) as refusal:
                    ask(paper)
                self.assertEqual(
                    str(refusal.exception),
                    f"not a registered paper size: {named}; "
                    "take one from PAPER_SIZES: A4, LETTER, A5",
                )

    def test_every_way_to_a_page_asks_the_design_for_its_smallest_paper(self) -> None:
        with TemporaryDirectory() as tmp:
            ways = {
                "print": lambda paper: render_frames_to_pdf(
                    inputs_for(Path(tmp), SEAL, "main", size=paper)
                ),
                "count": lambda paper: plan_document_summary(
                    inputs_for(Path(tmp), SEAL, "main", size=paper)
                ),
                "codes": lambda paper: plan_qr_pages(SEAL, paper, "main"),
                "elements": lambda paper: plan_page_elements(SEAL, paper, "main"),
            }
            refusal = "page size is outside the supported dimensions: design='seal'.*page=A5"

            for name, ask in ways.items():
                with self.subTest(way=name):
                    with self.assertRaisesRegex(ValueError, refusal):
                        ask(A5)
                    ask(A4)
                    ask(LETTER)


if __name__ == "__main__":
    unittest.main()
