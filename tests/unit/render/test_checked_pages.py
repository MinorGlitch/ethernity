"""Report a page only once it was read back from its PDF without a fault."""

from dataclasses import replace
from functools import partial

import pytest

from ethernity.config import AppConfig
from ethernity.qr.codec import QrConfig
from ethernity.render import pdf_appearance, validation
from ethernity.render.errors import RenderValidationError
from ethernity.render.pdf_appearance import validate_pdf_appearance
from ethernity.render.service import RenderService
from ethernity.render.types import LayoutReport, PageLayout, RenderRect
from ethernity.security import DisposableWorkerError
from tests.support.documents import document, rewrite_page_paint


def _check(inputs, result, on_page):
    return validate_pdf_appearance(
        path=inputs.output_path,
        layout_report=result.layout_report,
        render_qr=inputs.render_qr,
        document_label="test document",
        on_page=on_page,
    )


@pytest.mark.slow
def test_progress_does_not_change_what_the_scanner_decodes(printed_sample):
    sample = printed_sample("sentinel", "main", "A4")
    heard = []
    decoded = _check(sample.inputs, sample.result, lambda *event: heard.append(event))
    assert heard == [(1, 3), (2, 3), (3, 3)]
    assert len(decoded) == 20
    assert _check(sample.inputs, sample.result, None) == decoded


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


@pytest.fixture
def check_three_pages():
    # The worker is replaced in these tests. Only its progress messages matter.
    pages = tuple(
        PageLayout(index, RenderRect(0, 0, 210, 297), (), (), (), ()) for index in (1, 2, 3)
    )
    return partial(
        validate_pdf_appearance,
        path="unused.pdf",
        layout_report=LayoutReport("direct_pdf", 3, pages),
        render_qr=True,
        document_label="test document",
    )


def test_only_new_in_range_pages_are_reported(monkeypatch, check_three_pages):
    heard = []

    def worker(*args, on_step, **kwargs):
        for step in (0, -1, 1, 1, 4, 99, 2, 1, 2, 3, 3):
            on_step(step)
        return (b"code",)

    monkeypatch.setattr(pdf_appearance, "run_disposable_worker", worker)
    assert check_three_pages(on_page=lambda *event: heard.append(event)) == (b"code",)
    assert heard == [(1, 3), (2, 3), (3, 3)]


def test_a_silent_scan_installs_no_worker_listener(monkeypatch, check_three_pages):
    def worker(*args, on_step, **kwargs):
        assert on_step is None
        return ()

    monkeypatch.setattr(pdf_appearance, "run_disposable_worker", worker)
    assert check_three_pages(on_page=None) == ()


def test_a_worker_failure_preserves_completed_progress(monkeypatch, check_three_pages):
    def worker(*args, on_step, **kwargs):
        on_step(1)
        raise DisposableWorkerError("PDF worker failed: page 2")

    monkeypatch.setattr(pdf_appearance, "run_disposable_worker", worker)
    heard = []
    with pytest.raises(RenderValidationError, match="^PDF worker failed: page 2$"):
        check_three_pages(on_page=lambda *event: heard.append(event))
    assert heard == [(1, 3)]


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
    inputs.on_checked_page("main", 1, 2)
    assert (drawn, checked) == ([], [("main", 1, 2)])


@pytest.mark.slow
@pytest.mark.parametrize("role,pages", (("main", 3), ("shard", 1)))
def test_each_page_is_reported_with_its_document_type(printed_sample, role, pages):
    sample = printed_sample("sentinel", role, "A4")
    heard = []
    inputs = replace(sample.inputs, on_checked_page=lambda *event: heard.append(event))
    validation.validate_rendered_pdf_document(
        inputs=inputs, result=sample.result, document_label="test document"
    )
    assert heard == [(role, page, pages) for page in range(1, pages + 1)]


def test_documents_without_progress_do_not_subscribe_to_scan_events(monkeypatch, printed_sample):
    sample = printed_sample("sentinel", "shard", "A4")

    class Seen(Exception):
        pass

    def check(*, on_page, **kwargs):
        assert on_page is None
        raise Seen

    monkeypatch.setattr(validation, "validate_pdf_appearance", check)
    with pytest.raises(Seen):
        validation.validate_rendered_pdf_document(
            inputs=sample.inputs, result=sample.result, document_label="test document"
        )
