"""Regressions that validate the emitted PDF independently of renderer layouts."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from scripts import render_visual_baselines as baselines

from ethernity.encoding.framing import encode_frame
from ethernity.encoding.qr_payloads import encode_qr_payload
from ethernity.qr.codec import QrConfig, qr_bytes
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.checks import build_rendered_document_summary, extract_pdf_text
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.direct_pdf.surface import FpdfSurface
from ethernity.render.errors import RenderValidationError
from ethernity.render.recovery_meta import build_recovery_meta
from ethernity.render.types import DocumentOrigin, RenderInputs, ShardPosition
from ethernity.render.validation import validate_rendered_pdf_document
from tests.support.documents import document, printed_pages, rewrite_page_paint, sample_document
from tests.support.samples import DESIGNS, SHARD_KINDS

pytestmark = pytest.mark.usefixtures("reuse_qr_images")


def _inputs(tmp_path: Path, design: str, role: str) -> RenderInputs:
    return sample_document(tmp_path / f"{design}-{role}.pdf", design, role)


def _validate(inputs: RenderInputs, result: object) -> None:
    validate_rendered_pdf_document(inputs=inputs, result=result, document_label="test document")


# All built-in designs give the first main code a white backing. Alpha compositing
# can leave isolated dark pixels, so a translucent code can fail at decoding.
@pytest.mark.parametrize(
    "dark,error",
    (
        pytest.param((0, 0, 0, 3), "no usable QR payloads", id="translucent"),
        pytest.param("#fefefe", "insufficient print contrast", id="opaque"),
    ),
)
def test_faint_composed_qrs_are_rejected(tmp_path: Path, dark, error: str) -> None:
    inputs = replace(
        document(tmp_path, "archive", "main"), qr_config=QrConfig(dark=dark, light="white")
    )
    result = render_frames_to_pdf(inputs)
    with pytest.raises(RenderValidationError, match=error):
        _validate(inputs, result)


# Only the PDF paint operators change. The same reader checks every design.
@pytest.mark.parametrize("invisible", (True, False), ids=("invisible-mode", "covered-page"))
@pytest.mark.xdist_group("archive")
def test_invisible_recovery_text_is_rejected(rendered_sample, invisible: bool) -> None:
    inputs, result = rendered_sample("archive", "recovery")
    rewrite_page_paint(inputs, prefix=b"3 Tr\n" if invisible else b"", cover=not invisible)
    error = "invisible or incorrect" if invisible else "covered or unreadable printed text"
    with pytest.raises(RenderValidationError, match=error):
        _validate(inputs, result)


@pytest.mark.parametrize(
    "printed,error",
    (
        (None, "is missing recovery passphrase placements"),
        ("wrong words", "has an incorrect recovery passphrase"),
    ),
)
def test_a_heading_cannot_supply_the_printed_passphrase(tmp_path, printed, error):
    expected = document(tmp_path, "archive", "recovery", phrase="MAIN FRAME")
    actual = document(tmp_path, "archive", "recovery", phrase=printed)
    result = render_frames_to_pdf(actual)
    # The PDF agrees with its layout, and the expected words occur as a fallback heading.
    assert "MAIN FRAME" in extract_pdf_text(PdfReader(actual.output_path))
    with pytest.raises(RenderValidationError, match=f"^test document {error}$"):
        _validate(expected, result)


# A passphrase is told from the rest by its mark in the PDF, which is the same in every design.
# The long one has to break in the width that its design gives it.
CONFUSING_SECRETS = (
    pytest.param("archive", '1/2 "hello"', id="archive-part-looking-literal"),
    pytest.param("archive", "Main frame", id="archive-main-heading"),
    pytest.param("archive", "AUTH FRAME", id="archive-auth-heading"),
    *(pytest.param(design, "a" * 600, id=f"{design}-oversized-token") for design in DESIGNS),
)


@pytest.mark.parametrize("design,secret", CONFUSING_SECRETS)
def test_secret_data_is_not_inferred_as_document_structure(
    tmp_path: Path, design: str, secret: str
) -> None:
    # Both fallback headings must be present. Their payload size is immaterial here.
    sample = _inputs(tmp_path, design, "recovery")
    frames = tuple(replace(frame, data=frame.data[:64]) for frame in sample.frames)
    inputs = replace(
        sample,
        frames=frames,
        fallback_sections=tuple(
            replace(section, frame=frame)
            for section, frame in zip(sample.fallback_sections, frames, strict=True)
        ),
        recovery_meta=build_recovery_meta(
            passphrase=secret, quorum_threshold=None, quorum_shares=None, signing_pub=None
        ),
    )
    _validate(inputs, render_frames_to_pdf(inputs))


def _with_two_codes_swapped(tmp_path: Path, role: str) -> tuple[RenderInputs, object]:
    """Print a document whose second and third codes stand in each other's place."""
    inputs = _inputs(tmp_path, "archive", role)
    payloads = inputs.qr_payloads or tuple(encode_frame(frame) for frame in inputs.frames)
    replacements = {payloads[1]: payloads[2], payloads[2]: payloads[1]}
    qr_image = document_inputs.qr_image

    def swap(payload, **kwargs):
        return qr_image(replacements.get(payload, payload), **kwargs)

    with mock.patch.object(document_inputs, "qr_image", swap):
        return inputs, render_frames_to_pdf(inputs)


def test_codes_of_a_kit_out_of_reading_order_are_rejected(tmp_path: Path) -> None:
    inputs, result = _with_two_codes_swapped(tmp_path, "kit")
    with pytest.raises(RenderValidationError, match="kit reading order"):
        _validate(inputs, result)


def test_codes_of_a_main_document_may_stand_in_any_order(tmp_path: Path) -> None:
    _validate(*_with_two_codes_swapped(tmp_path, "main"))


def test_kit_rejects_a_duplicated_loader_with_a_consistent_physical_layout(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, "archive", "kit")
    payloads = tuple(inputs.qr_payloads or ())
    expanded_payloads = (payloads[0], *payloads)
    rendered_inputs = replace(
        inputs,
        frames=tuple(
            replace(inputs.frames[0], index=index, total=len(expanded_payloads))
            for index in range(len(expanded_payloads))
        ),
        qr_payloads=expanded_payloads,
    )
    result = render_frames_to_pdf(rendered_inputs)
    assert result.document_summary is not None
    result = replace(
        result,
        document_summary=build_rendered_document_summary(
            inputs,
            encoded_payload_count=len(payloads),
            physical_qr_count=len(expanded_payloads),
            physical_qr_payload_indexes=(0, *range(len(payloads))),
            page_count=result.document_summary.page_count,
            fallback_summary=None,
        ),
    )
    with pytest.raises(RenderValidationError, match="kit reading order"):
        _validate(inputs, result)


@pytest.mark.xdist_group("sentinel")
def test_blank_pdf_with_original_layouts_and_resources_is_rejected(rendered_sample) -> None:
    inputs, result = rendered_sample("sentinel", "main")
    reader = PdfReader(inputs.output_path)
    writer = PdfWriter()
    for page in reader.pages:
        page[NameObject("/Contents")] = DecodedStreamObject()
        writer.add_page(page)
    writer.write(inputs.output_path)
    with pytest.raises(
        RenderValidationError, match="painted text does not match its layout report"
    ):
        _validate(inputs, result)


def test_unpainted_qr_resources_are_rejected(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, "sentinel", "main")
    with mock.patch.object(FpdfSurface, "draw_image_bytes"):
        result = render_frames_to_pdf(inputs)
    with pytest.raises(RenderValidationError, match="image paint"):
        _validate(inputs, result)


def test_each_expected_inventory_row_needs_its_own_complete_id(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, "forge", "kit_index")
    # A suffix, a numeric prefix and a duplicate each account for one missing sheet.
    missing = ("SHARD-01", "SHARD-10", "SHARD-02")
    remaining = ("SIGNING-SHARD-01", "SHARD-100", "SHARD-02")
    expected = missing + remaining
    rows = [{"component_id": name, "detail": "Printed sheet"} for name in expected]
    inputs = replace(inputs, context={**inputs.context, "inventory_rows": rows})
    incomplete = replace(inputs, context={**inputs.context, "inventory_rows": rows[len(missing) :]})
    result = render_frames_to_pdf(incomplete)
    with pytest.raises(RenderValidationError, match="missing expected inventory rows") as error:
        validate_rendered_pdf_document(
            inputs=inputs, result=result, document_label="inventory", expected_text=expected
        )
    assert error.value.details["missing_component_ids"] == list(missing)
    assert error.value.details["missing_component_ids_count"] == 3


@pytest.mark.parametrize("omit", (True, False), ids=("omitted", "substituted"))
def test_incorrect_kit_instruction_with_original_layout_is_rejected(tmp_path, omit) -> None:
    inputs = _inputs(tmp_path, "archive", "kit")
    draw_text = FpdfSurface.draw_text

    def corrupt_instruction(surface, x, y, text, style):
        if "Copy both scans" in text:
            if omit:
                return
            text = text.replace("Copy both scans", "Skip both scans")
        draw_text(surface, x, y, text, style)

    with mock.patch.object(FpdfSurface, "draw_text", corrupt_instruction):
        result = render_frames_to_pdf(inputs)
    assert any(
        "Copy both scans" in line.text
        for component in result.layout_report.pages[-1].components
        for line in component.text_lines
    )
    with pytest.raises(RenderValidationError, match="painted text has missing or incorrect"):
        _validate(inputs, result)


def test_unicode_qr_payload_uses_the_utf8_identity_recorded_in_the_layout(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path, "sentinel", "main")
    inputs = replace(
        inputs,
        frames=(replace(inputs.frames[0], index=0, total=1),),
        qr_payloads=("unicode recovery caf\u00e9 " * 6,),
    )
    _validate(inputs, render_frames_to_pdf(inputs))


def test_white_on_white_qr_is_rejected_before_output(tmp_path: Path) -> None:
    inputs = replace(
        _inputs(tmp_path, "archive", "main"), qr_config=QrConfig(dark="white", light="#ffffff")
    )
    with pytest.raises(ValueError, match="darker"):
        render_frames_to_pdf(inputs)
    assert not Path(inputs.output_path).exists()


@pytest.mark.parametrize("replacement", (None, "wrongsecret"), ids=("missing", "substituted"))
def test_wrong_passphrase_with_original_layout_is_rejected(
    tmp_path: Path, replacement: str | None
) -> None:
    inputs = document(tmp_path, "forge", "recovery", phrase="violet bronzesecret")
    draw_text = FpdfSurface.draw_text

    def change_secret(surface, x, y, text, style):
        if "bronzesecret" in text:
            if replacement is None:
                return
            text = text.replace("bronzesecret", replacement)
        draw_text(surface, x, y, text, style)

    with mock.patch.object(FpdfSurface, "draw_text", change_secret):
        result = render_frames_to_pdf(inputs)
    with pytest.raises(
        RenderValidationError, match="painted text has missing or incorrect recovery passphrase"
    ):
        _validate(inputs, result)


def test_a_quorum_in_another_field_cannot_replace_the_printed_quorum(tmp_path):
    # Ledger prefixes the quorum with its label. The desired quorum occurs in the passphrase.
    inputs = document(tmp_path, "ledger", "recovery", phrase="3 of 3")
    result = render_frames_to_pdf(inputs)
    assert inputs.recovery_meta is not None and inputs.recovery_meta.quorum_value == "2 of 3"
    assert "3 of 3" in extract_pdf_text(PdfReader(inputs.output_path))
    expected = replace(inputs, recovery_meta=replace(inputs.recovery_meta, quorum_value="3 of 3"))
    with pytest.raises(
        RenderValidationError,
        match="^test document is missing or has an incorrect recovery quorum$",
    ):
        _validate(expected, result)


def test_the_entire_printed_signing_key_must_match(tmp_path):
    inputs = document(tmp_path, "archive", "recovery")
    result = render_frames_to_pdf(inputs)
    # Keep every group except the last byte of the final line.
    assert inputs.recovery_meta is not None
    first, last = inputs.recovery_meta.signing_pub_lines
    assert last.endswith("31")
    expected = replace(inputs.recovery_meta, signing_pub_lines=(first, last[:-2] + "32"))
    with pytest.raises(
        RenderValidationError,
        match="^test document is missing or has an incorrect recovery signing public key$",
    ):
        _validate(replace(inputs, recovery_meta=expected), result)


@pytest.mark.xdist_group("sentinel")
def test_document_and_layout_page_counts_are_required_without_fallback(printed_sample) -> None:
    sample = printed_sample("sentinel", "main", "A4")
    inputs, result = sample.inputs, sample.result
    with pytest.raises(RenderValidationError, match="layout report"):
        _validate(inputs, replace(result, layout_report=None))
    assert result.document_summary is not None
    with pytest.raises(RenderValidationError, match="page count"):
        _validate(
            inputs,
            replace(result, document_summary=replace(result.document_summary, page_count=999)),
        )


@pytest.mark.parametrize("design", DESIGNS)
@pytest.mark.parametrize("role", SHARD_KINDS)
def test_threshold_one_sheet_warns_what_it_alone_can_recover(tmp_path, design, role):
    expected = "the passphrase" if role == "shard" else "the signing key"
    inputs = replace(
        _inputs(tmp_path, design, role), shard=ShardPosition(index=1, total=2, threshold=1)
    )
    for origin in ("root_backup", "rebuilt_backup", "replacement_recovery"):
        variant = replace(inputs, origin=DocumentOrigin(kind=origin))
        _, (printed,) = printed_pages(variant)
        text = printed.lower()
        if origin == "replacement_recovery":
            assert "replacement" in text
        if origin == "rebuilt_backup":
            assert "rebuilt backup" in text
        assert f"this shard alone can recover {expected}" in text
        assert "alone is insufficient" not in text
        assert "shard alone cannot" not in text
        assert "threshold protected" not in text
        if role == "signing_key_shard":
            assert "the signing key signs new shards and updates" in text


def test_qr_matrix_compares_identity_multiplicity_and_kit_order() -> None:
    assert not baselines.qr_payloads_match((b"expected",), (b"wrong",))
    assert not baselines.qr_payloads_match((b"a", b"a", b"b"), (b"a", b"b", b"b"))
    assert not baselines.qr_payloads_match((b"shell", b"chunk"), (b"chunk", b"shell"), ordered=True)
    assert baselines.qr_payloads_match((b"a", b"b"), (b"b", b"a"))


def test_readable_but_wrong_qr_payloads_fail_after_the_last_page(tmp_path, monkeypatch):
    # The same PDF must fail both the production readback and the independent scanners.
    heard = []

    def corrupt(inputs):
        inputs = replace(inputs, on_checked_page=lambda *report: heard.append(report))
        result = render_frames_to_pdf(inputs)
        with pytest.raises(RenderValidationError, match="QR payloads"):
            _validate(inputs, result)
        return result

    monkeypatch.setattr(
        document_inputs,
        "qr_image",
        lambda payload, **kwargs: qr_bytes(b"wrong:" + hashlib.sha256(payload).digest()),
    )
    rendered = baselines.render_baseline(
        baselines.VisualBaselineCase("sentinel", "main", "A4"),
        "direct",
        tmp_path,
        rasterize="never",
        raster_dpi=144,
        renderer=corrupt,
    )
    assert heard == [("main", page, 3) for page in (1, 2, 3)]
    assert rendered.decoded_qr_count == rendered.expected_qr_count
    assert rendered.qr_scan_succeeded is False
    if rendered.composited_qr_scan_skipped_reason is None:
        assert rendered.composited_decoded_qr_count == rendered.expected_qr_count
        assert rendered.composited_qr_scan_succeeded is False


# Sentinel gives the first code a larger slot. Exercise both codecs there.
NEAR_CAPACITY = (("raw", 2048), ("base64", 1660))


@pytest.mark.parametrize(
    "design,codes",
    [
        *(pytest.param(design, NEAR_CAPACITY, id=design) for design in DESIGNS),
        pytest.param("sentinel", NEAR_CAPACITY[::-1], id="sentinel-base64-first"),
    ],
)
def test_near_capacity_main_payloads_decode_from_whole_pages(tmp_path, design, codes):
    inputs = _inputs(tmp_path, design, "main")
    frames = tuple(
        replace(inputs.frames[index], total=2, data=hashlib.shake_256(b"capacity").digest(size))
        for index, (_, size) in enumerate(codes)
    )
    payloads = tuple(
        encode_qr_payload(encode_frame(frame), codec=codec)
        for frame, (codec, _) in zip(frames, codes, strict=True)
    )
    inputs = replace(inputs, frames=frames, qr_payloads=payloads)
    _validate(inputs, render_frames_to_pdf(inputs))
    decoded, reason = baselines.scan_composited_pdf_qr_payloads(Path(inputs.output_path), dpi=300)
    if reason:
        pytest.skip(reason)
    assert decoded == tuple(p.encode("ascii") if isinstance(p, str) else p for p in payloads)
