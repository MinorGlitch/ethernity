import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES, MAX_MAIN_FRAME_DATA_BYTES
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.page_sizes import PaperSize, resolve_paper_size
from ethernity.render.backend_dispatch import plan_document_summary, render_frames_to_pdf
from ethernity.render.designs import DesignDefinition, list_design_definitions
from ethernity.render.doc_types import DOC_TYPE_RECOVERY
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, FallbackSection, RenderInputs

_FALLBACK_GROUP_SIZE = 4
_PAPERS = ("A4", "LETTER", "MINIMUM")


def _recovery_designs() -> dict[str, DesignDefinition]:
    return {
        name: design
        for name, design in list_design_definitions().items()
        if DOC_TYPE_RECOVERY in design.documents
    }


def _paper(design: DesignDefinition, name: str) -> PaperSize:
    if name != "MINIMUM":
        return resolve_paper_size(name)
    page_support = design.page_support_for(DOC_TYPE_RECOVERY)
    return PaperSize(
        "MINIMUM",
        f"{design.name} minimum recovery page",
        page_support.minimum_width_mm,
        page_support.minimum_height_mm,
    )


def _maximum_main_frame() -> Frame:
    return Frame(
        version=VERSION,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=b"\x00" * DOC_ID_LEN,
        index=0,
        total=1,
        data=b"\x00" * MAX_MAIN_FRAME_DATA_BYTES,
    )


def _zbase32_char_count(byte_count: int) -> int:
    return (byte_count * 8 + 4) // 5


def _fallback_payload_char_count(line: str) -> int:
    return sum(character not in {" ", "-"} for character in line)


def _recovery_inputs(
    output_path: Path,
    *,
    design_name: str,
    paper_size: PaperSize,
    main_bytes: int = 12_000,
) -> RenderInputs:
    doc_id = b"\x33" * DOC_ID_LEN
    auth_frame = Frame(
        version=VERSION,
        frame_type=FrameType.AUTH,
        doc_id=doc_id,
        index=0,
        total=1,
        data=b"a" * 500,
    )
    main_frame = Frame(
        version=VERSION,
        frame_type=FrameType.MAIN_DOCUMENT,
        doc_id=doc_id,
        index=0,
        total=1,
        data=b"m" * main_bytes,
    )
    return RenderInputs(
        frames=(auth_frame, main_frame),
        output_path=output_path,
        context={
            "paper_size": paper_size.name,
            "doc_id": doc_id.hex(),
            "created_timestamp_utc": "2026-07-13 12:00 UTC",
        },
        doc_type=DOC_TYPE_RECOVERY,
        design_name=design_name,
        origin=DocumentOrigin(kind="root_backup"),
        render_qr=False,
        render_fallback=True,
        recovery_meta=build_recovery_meta(
            passphrase="alpha bravo charlie delta echo foxtrot",
            quorum_threshold=2,
            quorum_shares=3,
            signing_pub=b"\x31" * 32,
        ),
        fallback_sections=(
            FallbackSection(label="AUTH FRAME", frame=auth_frame),
            FallbackSection(label="MAIN FRAME", frame=main_frame),
        ),
        page_size=paper_size,
    )


class TestFallbackRenderBounds(unittest.TestCase):
    def test_every_recovery_renderer_prints_its_sections_in_lines_long_enough(self) -> None:
        encoded_char_count = _zbase32_char_count(len(encode_frame(_maximum_main_frame())))
        minimum_payload_chars = math.ceil(encoded_char_count / MAX_FALLBACK_LINES)
        manifests = tuple(_recovery_designs().values())

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for manifest in manifests:
                for paper_size in (_paper(manifest, name) for name in _PAPERS):
                    with self.subTest(design=manifest.name, paper_size=paper_size.name):
                        inputs = _recovery_inputs(
                            root / manifest.name / paper_size.name.lower() / "recovery.pdf",
                            design_name=manifest.name,
                            paper_size=paper_size,
                        )
                        Path(inputs.output_path).parent.mkdir(parents=True, exist_ok=True)

                        result = render_frames_to_pdf(inputs)

                        self.assertIsNotNone(result.fallback_summary)
                        self.assertIsNotNone(result.layout_report)
                        assert result.fallback_summary is not None
                        assert result.layout_report is not None
                        self.assertFalse(result.layout_report.overflow)
                        emitted = iter(result.fallback_summary.emitted_fallback_lines)
                        for section in inputs.fallback_sections or ():
                            remaining = _zbase32_char_count(len(encode_frame(section.frame)))
                            while remaining > 0:
                                line_payload_chars = _fallback_payload_char_count(next(emitted))
                                self.assertLessEqual(line_payload_chars, remaining)
                                remaining -= line_payload_chars
                                if remaining > 0:
                                    self.assertGreaterEqual(
                                        line_payload_chars,
                                        minimum_payload_chars,
                                    )
                        with self.assertRaises(StopIteration):
                            next(emitted)


@pytest.mark.parametrize("paper", _PAPERS)
@pytest.mark.parametrize("design_name", sorted(_recovery_designs()))
def test_largest_main_frame_is_printed_in_no_more_lines_than_the_cap(
    design_name: str, paper: str
) -> None:
    inputs = _recovery_inputs(
        Path("not-written.pdf"),
        design_name=design_name,
        paper_size=_paper(_recovery_designs()[design_name], paper),
        main_bytes=MAX_MAIN_FRAME_DATA_BYTES,
    )
    auth, main = (
        _zbase32_char_count(len(encode_frame(section.frame)))
        for section in inputs.fallback_sections or ()
    )

    summary = plan_document_summary(inputs).fallback_summary

    assert summary is not None
    lines = iter(summary.emitted_fallback_lines)
    while auth > 0:
        auth -= _fallback_payload_char_count(next(lines))
    main_lines = tuple(lines)
    assert auth == 0
    assert sum(map(_fallback_payload_char_count, main_lines)) == main
    assert 10_000 <= len(main_lines) <= MAX_FALLBACK_LINES


if __name__ == "__main__":
    unittest.main()
