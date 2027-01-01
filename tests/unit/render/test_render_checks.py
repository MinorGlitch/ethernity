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

from dataclasses import replace
from types import SimpleNamespace

import pytest

from ethernity.core.bounds import MAX_FALLBACK_LINES
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType, encode_frame
from ethernity.encoding.zbase32 import encode_zbase32
from ethernity.render import checks
from ethernity.render.errors import RenderValidationError
from ethernity.render.fallback_text import format_zbase32_lines
from ethernity.render.types import (
    FallbackSection,
    FallbackSummary,
    LayoutReport,
    PageLayout,
    RenderedDocumentSummary,
    RenderRect,
)
from tests.support.documents import document

MAIN = Frame(VERSION, FrameType.MAIN_DOCUMENT, b"\xaa" * DOC_ID_LEN, 0, 1, b"main")
AUTH = replace(MAIN, frame_type=FrameType.AUTH, data=b"auth")
SHARD = replace(MAIN, frame_type=FrameType.KEY_DOCUMENT, data=b"shard")
OTHER_ID = b"\xbb" * DOC_ID_LEN
FIRST = PageLayout(1, RenderRect(0, 0, 210, 297), (), (), (), ())
SECOND = replace(FIRST, page_number=2)


def test_layout_must_include_all_pages_in_order():
    with pytest.raises(RenderValidationError, match="missing render layout report"):
        checks.validate_layout_report(
            document_label="guide", layout_report=None, expected_page_count=1
        )
    for count, pages in [(1, (FIRST, SECOND)), (2, (SECOND, FIRST))]:
        with pytest.raises(RenderValidationError):
            checks.validate_layout_report(
                document_label="guide",
                layout_report=LayoutReport("direct", count, pages),
                expected_page_count=2,
            )


@pytest.mark.parametrize(
    "page",
    [
        replace(FIRST, overflow_component_ids=("fallback",)),
        replace(FIRST, out_of_bounds_component_ids=("fallback",)),
    ],
    ids=["overflow", "outside"],
)
def test_clipped_pages_are_rejected(page):
    with pytest.raises(RenderValidationError, match="clipped or out-of-bounds"):
        checks.validate_layout_report(
            document_label="guide",
            layout_report=LayoutReport("direct", 1, (page,)),
            expected_page_count=1,
        )


def _qr_summary(inputs, indexes):
    digests = tuple(checks.qr_payload_digest(encode_frame(frame)) for frame in inputs.frames)
    return RenderedDocumentSummary(
        output_path=str(inputs.output_path),
        doc_type=inputs.doc_type,
        frame_digests=tuple(map(checks.frame_digest, inputs.frames)),
        encoded_payload_count=len(digests),
        physical_qr_count=len(indexes),
        qr_payload_digests=digests,
        physical_qr_payload_indexes=indexes,
        physical_qr_payload_digests=tuple(digests[i] for i in indexes),
    )


def test_frame_identity_is_checked_independently_of_the_qr_payload(tmp_path):
    inputs = document(tmp_path, "sentinel", "main")
    summary = _qr_summary(inputs, (0,))
    checks.validate_rendered_document_summary(
        document_label="backup", inputs=inputs, document_summary=summary
    )
    with pytest.raises(RenderValidationError, match="frame digests"):
        checks.validate_rendered_document_summary(
            document_label="backup",
            inputs=inputs,
            document_summary=replace(summary, frame_digests=("wrong",)),
        )


def test_printing_one_code_twice_cannot_replace_the_second_code(tmp_path):
    frames = (replace(MAIN, total=2), replace(MAIN, total=2, index=1, data=b"other"))
    inputs = replace(document(tmp_path, "sentinel", "main"), frames=frames)
    with pytest.raises(RenderValidationError, match="omit or reorder"):
        checks.validate_rendered_document_summary(
            document_label="backup", inputs=inputs, document_summary=_qr_summary(inputs, (0, 0))
        )


def test_a_shard_can_repeat_its_only_code(tmp_path):
    inputs = document(tmp_path, "sentinel", "shard")
    checks.validate_rendered_document_summary(
        document_label="shard", inputs=inputs, document_summary=_qr_summary(inputs, (0, 0))
    )


def test_a_document_without_codes_cannot_report_one(tmp_path):
    inputs = replace(document(tmp_path, "sentinel", "recovery"), render_fallback=False)
    summary = checks.build_rendered_document_summary(
        inputs, encoded_payload_count=1, physical_qr_count=0, fallback_summary=None
    )
    assert (summary.encoded_payload_count, summary.physical_qr_count) == (1, 0)
    checks.validate_rendered_document_summary(
        document_label="guide", inputs=inputs, document_summary=summary
    )
    with pytest.raises(RenderValidationError, match="physical QR count"):
        checks.validate_rendered_document_summary(
            document_label="guide",
            inputs=inputs,
            document_summary=replace(summary, physical_qr_count=1),
        )


def _summary(frame, label, lines):
    return FallbackSummary(
        section_frame_digests=(checks.frame_digest(frame),),
        section_titles=(label,),
        expected_section_count=1,
        emitted_block_count=1,
        emitted_line_count=len(lines),
        consumed_section_count=1,
        fully_consumed=True,
        emitted_fallback_lines=tuple(lines),
    )


def test_every_fallback_frame_must_be_consumed():
    summary = _summary(MAIN, "Main Frame", ["line"])
    checks.validate_fallback_summary(
        document_label="guide", frames=(MAIN,), fallback_summary=summary
    )
    missing = replace(
        summary,
        emitted_block_count=0,
        emitted_line_count=0,
        consumed_section_count=0,
        fully_consumed=False,
        emitted_fallback_lines=(),
    )
    with pytest.raises(RenderValidationError, match="did not emit all fallback") as error:
        checks.validate_fallback_summary(
            document_label="guide", frames=(MAIN,), fallback_summary=missing
        )
    assert error.value.details["fully_consumed"] is False


def _lines(frame, width=24):
    return format_zbase32_lines(
        encode_zbase32(encode_frame(frame)), group_size=4, line_length=width, line_count=None
    )


def _numbered(lines, start=1):
    return "\n".join(f"{n:02d}. {line}" for n, line in enumerate(lines, start))


def _check(text, *sections, summary=None):
    """Supply the same extracted page through both pypdf text interfaces."""

    def extract_text(visitor_text=None, **_kwargs):
        if visitor_text:
            visitor_text(text, None, None, None, None)
        return text

    checks.validate_fallback_text_in_pdf(
        document_label="guide",
        reader=SimpleNamespace(pages=[SimpleNamespace(extract_text=extract_text)]),
        fallback_sections=sections,
        fallback_summary=summary,
    )


def test_collapsed_spacing_in_extracted_text():
    lines = _lines(AUTH)
    collapsed = _numbered(line.replace(" ", "") for line in lines)
    _check(
        "Auth Frame\n" + collapsed,
        FallbackSection("Auth Frame", AUTH),
        summary=_summary(AUTH, "Auth Frame", lines),
    )


def test_long_fallback_numbering_at_digit_and_format_boundaries(subtests):
    frame = replace(MAIN, data=b"x" * 300)
    lines = _lines(frame)
    assert len(lines) > 10
    for start in (1, 9990, 50000 - len(lines) + 1):
        with subtests.test(start=start):
            _check("Main Frame\n" + _numbered(lines, start), FallbackSection("Main Frame", frame))


def test_only_fallback_lines_count_against_the_limit():
    metadata = "page metadata\n" * (MAX_FALLBACK_LINES + 1)
    _check(metadata + "Main Frame\n" + _numbered(_lines(MAIN)), FallbackSection("Main Frame", MAIN))
    frame = replace(MAIN, data=b"x" * 130_000)
    lines = _lines(frame, 4)
    assert len(lines) > MAX_FALLBACK_LINES
    section = FallbackSection("Main Frame", frame)
    # The numbered reader abandons an overlong block. The independent raw-text
    # reader reports the line limit directly.
    with pytest.raises(RenderValidationError, match="no designated extractable payload"):
        _check("Main Frame\n" + _numbered(lines), section)
    with pytest.raises(RenderValidationError, match="exceeds MAX_FALLBACK_LINES"):
        _check("Main Frame\n" + "\n".join(lines), section)


def test_missing_malformed_clipped_and_reordered_lines(subtests):
    frame = replace(MAIN, data=b"x" * 80)
    lines = _lines(frame)
    cases = {
        "missing": lines[:-1],
        "malformed": [*lines[:-1], lines[-1] + "0"],
        "clipped": [*lines[:-1], lines[-1][:-1]],
        "reordered": [lines[1], lines[0], *lines[2:]],
    }
    for fault, bad in cases.items():
        with subtests.test(fault=fault), pytest.raises(RenderValidationError):
            _check("Main Frame\n" + _numbered(bad), FallbackSection("Main Frame", frame))


def test_a_shard_of_another_document_is_rejected():
    other = replace(SHARD, doc_id=OTHER_ID)
    with pytest.raises(RenderValidationError, match="document identity"):
        _check(
            "SHARD PAYLOAD\n" + "\n".join(_lines(other, 80)),
            FallbackSection("SHARD PAYLOAD", SHARD),
        )


def test_reordered_sections_are_rejected():
    main = "Main Frame\n" + _numbered(_lines(MAIN))
    auth = "Auth Frame\n" + _numbered(_lines(AUTH))
    with pytest.raises(RenderValidationError, match="reordered"):
        _check(
            main + "\n" + auth,
            FallbackSection("Auth Frame", AUTH),
            FallbackSection("Main Frame", MAIN),
        )


def test_a_labeled_foreign_section_is_rejected():
    text = (
        "Main Frame\n"
        + _numbered(_lines(MAIN))
        + "\nSHARD PAYLOAD\n"
        + "\n".join(_lines(SHARD, 80))
    )
    with pytest.raises(RenderValidationError, match="unexpected fallback section"):
        _check(text, FallbackSection("Main Frame", MAIN))


def test_a_foreign_frame_in_the_same_numbered_block_is_rejected():
    foreign = replace(MAIN, doc_id=OTHER_ID, data=b"other")
    with pytest.raises(RenderValidationError):
        _check(
            "Main Frame\n" + _numbered(_lines(MAIN) + _lines(foreign)),
            FallbackSection("Main Frame", MAIN),
        )


def test_duplicate_label_is_rejected():
    text = "Main Frame\n" + _numbered(_lines(MAIN)) + "\nFooter\nMain Frame\n03. specifications"
    with pytest.raises(RenderValidationError, match="duplicate 'Main Frame'"):
        _check(text, FallbackSection("Main Frame", MAIN))


def test_unicode_confusable_is_rejected():
    frame = replace(MAIN, doc_id=b"\xdd" * DOC_ID_LEN, data=b"\x06")
    text = "Main Frame\n" + _numbered(_lines(frame))
    assert "k" in text
    with pytest.raises(RenderValidationError):
        _check(text.replace("k", "\N{KELVIN SIGN}", 1), FallbackSection("Main Frame", frame))


def test_unlabeled_shard_cannot_contain_another_frame():
    foreign = replace(SHARD, doc_id=OTHER_ID, data=b"two")
    text = "MANUAL TRANSCRIPTION\n" + "\n".join(_lines(SHARD, 80) + _lines(foreign, 80))
    with pytest.raises(RenderValidationError):
        _check(text + "\nETHERNITY FOOTER", FallbackSection(None, SHARD))


def test_unlabeled_shard_cannot_be_followed_by_another_section():
    text = "MANUAL TRANSCRIPTION\n" + "\n".join(_lines(SHARD, 80))
    extra = "\nETHERNITY FOOTER\nAUTH FRAME\n" + "\n".join(
        _lines(replace(AUTH, doc_id=OTHER_ID), 80)
    )
    with pytest.raises(RenderValidationError, match="unexpected fallback section"):
        _check(text + extra, FallbackSection(None, SHARD))
