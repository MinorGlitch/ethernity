"""A page counts as checked only once it was read back from its PDF without a fault."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from ethernity.config import AppConfig
from ethernity.encoding.framing import DOC_ID_LEN, VERSION, Frame, FrameType
from ethernity.qr.codec import QrConfig, qr_bytes
from ethernity.render import pdf_appearance, validation
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.direct_pdf import document_inputs
from ethernity.render.errors import RenderValidationError
from ethernity.render.pdf_appearance import validate_pdf_appearance
from ethernity.render.service import RenderService
from ethernity.render.types import DocumentOrigin, LayoutReport, RenderInputs, RenderResult
from ethernity.security import DisposableWorkerError

PageReport = Callable[[int, int], None]
# What the ``rendered_sample`` fixture gives: the inputs and the result of a design and a kind.
RenderedSample = Callable[[str, str], tuple[RenderInputs, RenderResult]]


def _check(
    inputs: RenderInputs, result: RenderResult, on_page: PageReport | None
) -> tuple[bytes, ...]:
    assert result.layout_report is not None
    return validate_pdf_appearance(
        path=inputs.output_path,
        layout_report=result.layout_report,
        render_qr=inputs.render_qr,
        document_label="test document",
        on_page=on_page,
    )


def _cover_page(path: str | Path, number: int) -> None:
    """Paint a white sheet over one page of a PDF. The other pages stay as they are."""

    writer = PdfWriter()
    for index, page in enumerate(PdfReader(path).pages, start=1):
        if index == number:
            width, height = float(page.mediabox.width), float(page.mediabox.height)
            cover = f"\nq 1 g 0 0 {width} {height} re f Q\n".encode("ascii")
            stream = DecodedStreamObject()
            stream.set_data(page.get_contents().get_data() + cover)
            page[NameObject("/Contents")] = stream
        writer.add_page(page)
    writer.write(path)


@pytest.fixture
def heard() -> list[tuple[int, int]]:
    return []


@pytest.fixture
def hear(heard: list[tuple[int, int]]) -> PageReport:
    return lambda page, pages: heard.append((page, pages))


def test_every_page_is_told_once_and_in_order(
    rendered_sample: RenderedSample, heard: list[tuple[int, int]], hear: PageReport
) -> None:
    inputs, result = rendered_sample("sentinel", "main")

    decoded = _check(inputs, result, hear)

    assert heard == [(1, 3), (2, 3), (3, 3)]
    assert len(decoded) == 20


def test_the_check_finds_the_same_when_nobody_hears_of_the_pages(
    rendered_sample: RenderedSample, hear: PageReport
) -> None:
    inputs, result = rendered_sample("sentinel", "main")

    assert _check(inputs, result, None) == _check(inputs, result, hear)


@pytest.mark.parametrize("covered", (1, 2, 3))
def test_a_page_with_a_fault_is_not_told_and_neither_is_one_after_it(
    rendered_sample: RenderedSample,
    heard: list[tuple[int, int]],
    hear: PageReport,
    covered: int,
) -> None:
    inputs, result = rendered_sample("sentinel", "main")
    _cover_page(inputs.output_path, covered)

    with pytest.raises(RenderValidationError, match="insufficient print contrast"):
        _check(inputs, result, hear)

    assert heard == [(page, 3) for page in range(1, covered)]


def test_a_fault_is_described_the_same_when_nobody_hears_of_the_pages(
    rendered_sample: RenderedSample, hear: PageReport
) -> None:
    inputs, result = rendered_sample("sentinel", "main")
    _cover_page(inputs.output_path, 2)

    with pytest.raises(RenderValidationError) as told:
        _check(inputs, result, hear)
    with pytest.raises(RenderValidationError) as silent:
        _check(inputs, result, None)

    assert str(silent.value) == str(told.value)


def test_pages_are_told_before_what_their_codes_say_is_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rendered_sample: RenderedSample
) -> None:
    """Each page looks right and reads well, but what is on it is wrong, so the check still fails.

    The run ends there, and its screen shows no checked page any more.
    """

    heard: list[tuple[str, int, int]] = []
    inputs = replace(
        rendered_sample("sentinel", "main")[0],
        output_path=tmp_path / "wrong.pdf",
        on_checked_page=lambda *report: heard.append(report),
    )
    monkeypatch.setattr(
        document_inputs,
        "qr_image",
        lambda payload, **_kwargs: qr_bytes(b"wrong:" + hashlib.sha256(payload).digest()),
    )
    result = render_frames_to_pdf(inputs)

    with pytest.raises(RenderValidationError, match="QR payloads"):
        validation.validate_rendered_pdf_document(
            inputs=inputs, result=result, document_label="test document"
        )

    assert heard == [("main", page, 3) for page in (1, 2, 3)]


class _Worker:
    """Stands in for the process that checks a PDF, and reports ``steps``."""

    def __init__(self, *steps: int, error: Exception | None = None) -> None:
        self.steps = steps
        self.error = error
        self.on_step: Callable[[int], None] | None = None

    def __call__(
        self, _operation: str, _target: object, _args: object, **options: object
    ) -> tuple[bytes, ...]:
        self.on_step = cast(Callable[[int], None] | None, options["on_step"])
        for step in self.steps:
            assert self.on_step is not None
            self.on_step(step)
        if self.error is not None:
            raise self.error
        return (b"code",)


def _check_with(
    monkeypatch: pytest.MonkeyPatch,
    worker: _Worker,
    on_page: PageReport | None,
    *,
    layout: LayoutReport,
) -> tuple[bytes, ...]:
    monkeypatch.setattr(pdf_appearance, "run_disposable_worker", worker)
    return validate_pdf_appearance(
        path="made-up.pdf",
        layout_report=layout,
        render_qr=True,
        document_label="test document",
        on_page=on_page,
    )


@pytest.fixture
def three_pages(rendered_sample: RenderedSample) -> LayoutReport:
    layout = rendered_sample("sentinel", "main")[1].layout_report
    assert layout is not None and len(layout.pages) == 3
    return layout


@pytest.mark.parametrize(
    ("steps", "pages"),
    [
        ((1, 1, 2, 2, 3, 3), [1, 2, 3]),
        ((1, 2, 1, 3), [1, 2, 3]),
        ((0, -1, 1), [1]),
        ((1, 4, 99, 2), [1, 2]),
        ((), []),
    ],
    ids=("repeated", "backwards", "below the first", "past the last", "none"),
)
def test_steps_that_are_no_next_page_are_not_told(
    monkeypatch: pytest.MonkeyPatch,
    three_pages: LayoutReport,
    heard: list[tuple[int, int]],
    hear: PageReport,
    steps: tuple[int, ...],
    pages: list[int],
) -> None:
    assert _check_with(monkeypatch, _Worker(*steps), hear, layout=three_pages) == (b"code",)

    assert heard == [(page, 3) for page in pages]


def test_the_worker_is_not_listened_to_when_nobody_hears_of_the_pages(
    monkeypatch: pytest.MonkeyPatch, three_pages: LayoutReport
) -> None:
    worker = _Worker()

    _check_with(monkeypatch, worker, None, layout=three_pages)

    assert worker.on_step is None


def test_a_worker_that_fails_after_a_page_is_a_failed_check(
    monkeypatch: pytest.MonkeyPatch,
    three_pages: LayoutReport,
    heard: list[tuple[int, int]],
    hear: PageReport,
) -> None:
    worker = _Worker(1, error=DisposableWorkerError("PDF worker failed: page 2"))

    with pytest.raises(RenderValidationError, match="^PDF worker failed: page 2$"):
        _check_with(monkeypatch, worker, hear, layout=three_pages)

    assert heard == [(1, 3)]


def test_an_error_of_the_listener_is_not_taken_for_a_fault_of_the_pdf(
    rendered_sample: RenderedSample,
) -> None:
    inputs, result = rendered_sample("sentinel", "shard")

    def refuse(_page: int, _pages: int) -> None:
        raise LookupError("nobody listens")

    with pytest.raises(LookupError, match="nobody listens"):
        _check(inputs, result, refuse)


def _frame() -> Frame:
    return Frame(VERSION, FrameType.MAIN_DOCUMENT, b"\x42" * DOC_ID_LEN, 0, 1, b"checked")


def test_a_document_hears_of_its_checked_pages_with_its_type() -> None:
    config = SimpleNamespace(paper_size="A4", design_name="archive", qr_config=QrConfig())
    drawn: list[tuple[str, int, int]] = []
    checked: list[tuple[str, int, int]] = []
    service = RenderService(
        cast(AppConfig, config),
        on_page=lambda *report: drawn.append(report),
        on_checked_page=lambda *report: checked.append(report),
    )

    inputs = service.qr_inputs(
        (_frame(),), "ignored.pdf", origin=DocumentOrigin(kind="root_backup")
    )
    assert inputs.on_checked_page is not None
    inputs.on_checked_page("main", 1, 2)

    assert (drawn, checked) == ([], [("main", 1, 2)])


@pytest.mark.parametrize("role", ("main", "shard"))
def test_the_check_of_a_document_tells_its_type_with_each_page(
    rendered_sample: RenderedSample, role: str
) -> None:
    heard: list[tuple[str, int, int]] = []
    inputs, result = rendered_sample("sentinel", role)
    inputs = replace(inputs, on_checked_page=lambda *report: heard.append(report))

    validation.validate_rendered_pdf_document(
        inputs=inputs, result=result, document_label="test document"
    )

    pages = 3 if role == "main" else 1
    assert heard == [(role, page, pages) for page in range(1, pages + 1)]


def test_nobody_hears_of_a_document_that_did_not_ask(
    monkeypatch: pytest.MonkeyPatch, rendered_sample: RenderedSample
) -> None:
    given: list[object] = []

    class Seen(Exception):
        pass

    def check(**options: object) -> None:
        given.append(options["on_page"])
        raise Seen

    monkeypatch.setattr(validation, "validate_pdf_appearance", check)
    inputs, result = rendered_sample("sentinel", "shard")

    with pytest.raises(Seen):
        validation.validate_rendered_pdf_document(
            inputs=inputs, result=result, document_label="test document"
        )

    assert given == [None]
