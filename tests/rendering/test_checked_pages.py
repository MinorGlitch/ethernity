"""Report a page only once it was read back from its PDF without a fault."""

import pytest

from ethernity.config import AppConfig
from ethernity.qr.codec import QrConfig
from ethernity.render import validation
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.errors import RenderValidationError
from ethernity.render.pdf_appearance import validate_pdf_appearance
from ethernity.render.service import RenderService
from tests.support.documents import document, rewrite_page_paint

pytestmark = pytest.mark.xdist_group("sentinel")


def _check(inputs, result, on_page):
    return validate_pdf_appearance(
        path=inputs.output_path,
        layout_report=result.layout_report,
        render_qr=inputs.render_qr,
        document_label="test document",
        on_page=on_page,
    )


@pytest.mark.slow
def test_progress_reports_each_page_and_returns_every_payload(printed_sample):
    sample = printed_sample("sentinel", "main", "A4")
    heard = []
    decoded = _check(sample.inputs, sample.result, lambda *event: heard.append(event))
    assert heard == [(1, 3), (2, 3), (3, 3)]
    assert decoded == sample.inputs.encoded_payloads()


@pytest.mark.slow
@pytest.mark.parametrize("covered", (1, 2, 3))
def test_progress_stops_before_a_bad_page(rendered_sample, covered):
    inputs, result = rendered_sample("sentinel", "main")
    rewrite_page_paint(inputs, cover=True, number=covered)
    heard = []
    with pytest.raises(RenderValidationError, match="insufficient print contrast") as told:
        _check(inputs, result, lambda *event: heard.append(event))
    assert heard == [(page, 3) for page in range(1, covered)]
    if covered == 2:
        with pytest.raises(RenderValidationError) as silent:
            _check(inputs, result, None)
        assert str(silent.value) == str(told.value)


def test_a_listener_failure_is_not_a_fault_of_the_pdf(printed_sample):
    sample = printed_sample("sentinel", "shard", "A4")

    def refuse(page, pages):
        raise LookupError("nobody listens")

    with pytest.raises(LookupError, match="nobody listens"):
        _check(sample.inputs, sample.result, refuse)


def test_drawing_and_readback_have_independent_callbacks(tmp_path):
    main = document(tmp_path, "archive", "main")
    drawn, checked = [], []
    service = RenderService(
        AppConfig(design_name="archive", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=400),
        on_page=lambda *event: drawn.append(event),
        on_checked_page=lambda *event: checked.append(event),
    )
    inputs = service.qr_inputs(main.frames, main.output_path, origin=main.origin)
    result = render_frames_to_pdf(inputs)
    assert drawn == [("main", 0, 1), ("main", 1, 1)]
    assert not checked
    validation.validate_rendered_pdf_document(inputs=inputs, result=result, document_label="main")
    assert checked == [("main", 1, 1)]
