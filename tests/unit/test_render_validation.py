# Copyright (C) 2026 Alex Stoyanov
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with this program.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import unittest
from unittest import mock

from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.render.checks import (
    frame_digest,
    qr_payload_digest,
    validate_rendered_document_summary,
)
from ethernity.render.errors import RenderValidationError
from ethernity.render.types import (
    DocumentOrigin,
    FallbackSection,
    FallbackSummary,
    LayoutReport,
    RenderedDocumentSummary,
    RenderInputs,
    RenderResult,
)
from ethernity.render.validation import (
    validate_rendered_pdf_document,
)


class _Page:
    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _Reader:
    def __init__(self, text: str) -> None:
        self.pages = [_Page(text)]


class TestRenderValidation(unittest.TestCase):
    def test_fallback_document_validation_preserves_summary_check_order(self) -> None:
        frame = Frame(
            version=VERSION,
            frame_type=FrameType.MAIN_DOCUMENT,
            doc_id=b"\x11" * DOC_ID_LEN,
            index=0,
            total=1,
            data=b"ciphertext",
        )
        inputs = RenderInputs(
            frames=(frame,),
            design_name="sentinel",
            output_path="/tmp/recovery.pdf",
            context={},
            doc_type="recovery",
            render_qr=False,
            origin=DocumentOrigin(kind="root_backup"),
            fallback_sections=(FallbackSection(label="MAIN FRAME", frame=frame),),
        )
        fallback_summary = FallbackSummary(
            section_frame_digests=(frame_digest(frame),),
            section_titles=("MAIN FRAME",),
            expected_section_count=1,
            emitted_block_count=1,
            emitted_line_count=1,
            consumed_section_count=1,
            fully_consumed=True,
        )
        result = RenderResult(
            document_summary=RenderedDocumentSummary(
                output_path="/tmp/recovery.pdf",
                doc_type="recovery",
                frame_digests=(frame_digest(frame),),
                encoded_payload_count=1,
                page_count=1,
                physical_qr_count=0,
                fallback_summary=fallback_summary,
            ),
            layout_report=LayoutReport(backend="direct", page_count=1, pages=()),
        )
        reader = _Reader("Recovery Document")
        calls: list[str] = []

        def check_summary(**kwargs):
            calls.append("document")
            validate_rendered_document_summary(**kwargs)

        with (
            mock.patch("ethernity.render.validation.validate_painted_content"),
            mock.patch("ethernity.render.validation.validate_pdf_appearance", return_value=()),
            mock.patch(
                "ethernity.render.validation.validate_rendered_document_summary",
                side_effect=check_summary,
            ),
            mock.patch(
                "ethernity.render.validation.validate_pdf_has_pages",
                side_effect=lambda *_args, **_kwargs: calls.append("pages") or reader,
            ),
            mock.patch(
                "ethernity.render.validation.validate_layout_report",
                side_effect=lambda **_kwargs: calls.append("layout"),
            ),
            mock.patch(
                "ethernity.render.validation.validate_fallback_summary",
                side_effect=lambda **_kwargs: calls.append("fallback_summary"),
            ) as validate_fallback_summary,
            mock.patch(
                "ethernity.render.validation.validate_fallback_text_in_pdf",
                side_effect=lambda **_kwargs: calls.append("fallback_text"),
            ) as validate_fallback_text,
        ):
            validate_rendered_pdf_document(
                inputs=inputs,
                result=result,
                document_label="rendered recovery document",
            )

        self.assertEqual(
            calls,
            ["document", "pages", "fallback_summary", "fallback_text", "layout"],
        )
        self.assertIs(
            validate_fallback_summary.call_args.kwargs["fallback_summary"],
            fallback_summary,
        )
        self.assertIs(validate_fallback_text.call_args.kwargs["reader"], reader)

    def test_document_validation_requires_render_result(self) -> None:
        inputs = RenderInputs(
            frames=(),
            design_name="sentinel",
            output_path="/tmp/qr.pdf",
            context={},
            doc_type="qr",
            origin=DocumentOrigin(kind="root_backup"),
            render_fallback=False,
        )

        with self.assertRaises(RenderValidationError) as ctx:
            validate_rendered_pdf_document(
                inputs=inputs,
                result=object(),
                document_label="rendered QR document",
            )

        self.assertIn("renderer did not return RenderResult", str(ctx.exception))

    def test_document_validation_requires_rendered_document_summary(self) -> None:
        inputs = RenderInputs(
            frames=(),
            design_name="sentinel",
            output_path="/tmp/qr.pdf",
            context={},
            doc_type="qr",
            origin=DocumentOrigin(kind="root_backup"),
            render_fallback=False,
        )

        with self.assertRaises(RenderValidationError) as ctx:
            validate_rendered_pdf_document(
                inputs=inputs,
                result=RenderResult(),
                document_label="rendered QR document",
            )

        self.assertIn("missing rendered document summary", str(ctx.exception))

    def test_recovery_document_validation_requires_fallback_summary(self) -> None:
        frame = Frame(
            version=VERSION,
            frame_type=FrameType.MAIN_DOCUMENT,
            doc_id=b"\x11" * DOC_ID_LEN,
            index=0,
            total=1,
            data=b"ciphertext",
        )
        inputs = RenderInputs(
            frames=(frame,),
            design_name="sentinel",
            output_path="/tmp/recovery.pdf",
            context={},
            doc_type="recovery",
            origin=DocumentOrigin(kind="root_backup"),
            fallback_sections=(FallbackSection(label="MAIN FRAME", frame=frame),),
        )
        result = RenderResult(
            document_summary=RenderedDocumentSummary(
                output_path="/tmp/recovery.pdf",
                doc_type="recovery",
                frame_digests=(frame_digest(frame),),
                encoded_payload_count=1,
                page_count=1,
                physical_qr_count=1,
                qr_payload_digests=(qr_payload_digest(encode_frame(frame)),),
                physical_qr_payload_indexes=(0,),
                physical_qr_payload_digests=(qr_payload_digest(encode_frame(frame)),),
            )
        )

        with mock.patch(
            "ethernity.render.validation.validate_pdf_has_pages",
            return_value=_Reader("Recovery Document"),
        ):
            with self.assertRaises(RenderValidationError) as ctx:
                validate_rendered_pdf_document(
                    inputs=inputs,
                    result=result,
                    document_label="rendered recovery document",
                )

        self.assertIn("missing fallback render summary", str(ctx.exception))

    def test_kit_index_document_validation_checks_expected_inventory_text(self) -> None:
        inputs = RenderInputs(
            frames=(),
            design_name="sentinel",
            output_path="/tmp/recovery_kit_index.pdf",
            context={},
            doc_type="kit_index",
            origin=DocumentOrigin(kind="root_backup"),
            qr_payloads=(),
            render_qr=False,
            render_fallback=False,
        )
        result = RenderResult(
            layout_report=LayoutReport(backend="direct", page_count=1, pages=()),
            document_summary=RenderedDocumentSummary(
                output_path="/tmp/recovery_kit_index.pdf",
                doc_type="kit_index",
                frame_digests=(),
                encoded_payload_count=0,
                page_count=1,
                physical_qr_count=0,
            ),
        )

        with (
            mock.patch(
                "ethernity.render.validation.validate_pdf_has_pages",
                return_value=_Reader("Recovery Kit Index"),
            ),
            mock.patch("ethernity.render.validation.validate_layout_report"),
            mock.patch("ethernity.render.validation.validate_painted_content"),
            mock.patch("ethernity.render.validation.validate_pdf_appearance", return_value=()),
        ):
            with self.assertRaises(RenderValidationError) as ctx:
                validate_rendered_pdf_document(
                    inputs=inputs,
                    result=result,
                    document_label="rendered recovery kit index",
                    expected_text=("QR-DOC-01",),
                )

        self.assertIn("missing expected inventory rows", str(ctx.exception))
