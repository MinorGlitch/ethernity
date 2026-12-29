"""Standalone kit publication preserves the destination until validation succeeds."""

from dataclasses import replace
from pathlib import Path
from unittest import mock

import pytest
from pypdf import PdfReader

from ethernity.config import AppConfig
from ethernity.core.execution_control import (
    ExecutionControl,
    OperationCancelled,
    execution_session,
)
from ethernity.qr.codec import QrConfig
from ethernity.render.backend_dispatch import render_frames_to_pdf
from ethernity.render.errors import RenderValidationError
from ethernity.workflows.kit import service
from ethernity.workflows.kit.service import render_kit_qr_document
from ethernity.workflows.shared import events

_CONFIG = AppConfig(
    design_name="sentinel", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=1024
)
_UNREADABLE = replace(_CONFIG, qr_config=QrConfig(dark="#fefefe", light="white"))
_KIT_WITH_A_PROGRAM = b'<script>const p="' + b"A" * 4000 + b'";</script>'


@pytest.fixture(autouse=True)
def built_kit(monkeypatch: pytest.MonkeyPatch) -> mock.Mock:
    """Reads the built kit. It holds no program, so a test that makes the codes gives another."""

    load = mock.Mock(return_value=b"test bundle")
    monkeypatch.setattr(service, "_load_kit_bundle", load)
    return load


def _create_kit(
    path: Path, *, config: AppConfig | None = None, renderer=None, html_path: Path | None = None
):
    return render_kit_qr_document(
        output_path=path,
        config=config or _CONFIG,
        variant="lean",
        chunk_size=1200,
        payload_builder=lambda *_args: [b"shell", b"chunk-one", b"chunk-two"],
        render_pdf=renderer,
        html_path=html_path,
    )


@pytest.fixture
def older_kit(tmp_path: Path) -> tuple[Path, Path]:
    """The PDF and the web page of a kit that was saved before."""

    destination, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    destination.write_bytes(b"older PDF")
    html.write_bytes(b"older web page")
    return destination, html


def test_a_kit_that_can_not_be_drawn_leaves_the_old_one_and_nothing_else(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"older PDF")

    def fail_after_write(inputs):
        Path(inputs.output_path).write_bytes(b"partial PDF")
        raise OSError("paint failed")

    with pytest.raises(OSError, match="paint failed"):
        _create_kit(destination, renderer=fail_after_write)

    assert destination.read_bytes() == b"older PDF"
    assert set(tmp_path.iterdir()) == {destination}


def test_a_validated_kit_replaces_the_older_pdf_and_web_page(
    tmp_path: Path, older_kit: tuple[Path, Path]
) -> None:
    destination, html = older_kit
    result = _create_kit(destination, html_path=html)
    assert result.output_path == destination
    assert result.html_path == html
    # Three codes, and the two startup codes once more.
    assert result.chunk_count == 5
    assert len(PdfReader(destination).pages) > 0
    assert html.read_bytes() == b"test bundle"
    assert set(tmp_path.iterdir()) == {destination, html}


@pytest.mark.parametrize("level", ("Q", "H"))
def test_high_correction_is_lowered_only_for_the_startup_codes(
    tmp_path: Path, built_kit: mock.Mock, level: str
) -> None:
    built_kit.return_value = _KIT_WITH_A_PROGRAM
    printed_with: list[str] = []

    def render(inputs):
        printed_with.extend(config.error for config in inputs.qr_configs)
        return render_frames_to_pdf(inputs)

    # Publication reads every code back from the PDF before it saves the file.
    result = render_kit_qr_document(
        output_path=tmp_path / "kit.pdf",
        config=replace(_CONFIG, qr_config=QrConfig(error=level)),
        variant="lean",
        chunk_size=1200,
        render_pdf=render,
    )
    assert result.chunk_count == len(printed_with) > 6
    assert printed_with[:2] == printed_with[-2:] == ["M", "M"]
    assert set(printed_with[2:-2]) == {level}


def test_a_kit_prints_spares_and_both_startup_codes_twice(
    tmp_path: Path, built_kit: mock.Mock
) -> None:
    built_kit.return_value = _KIT_WITH_A_PROGRAM
    seen = []

    def render(inputs):
        seen.append(inputs)
        return render_frames_to_pdf(inputs)

    render_kit_qr_document(
        output_path=tmp_path / "kit.pdf",
        config=_CONFIG,
        variant="lean",
        chunk_size=1200,
        render_pdf=render,
    )
    (inputs,) = seen
    codes = inputs.qr_payloads
    assert codes[:2] == codes[-2:]
    assert [(label.word, label.number) for label in inputs.code_labels] == [
        ("START", 1),
        ("START", 2),
        *(("PART", number) for number in range(3, len(codes) - 3)),
        ("SPARE", len(codes) - 3),
        ("SPARE", len(codes) - 2),
        ("START COPY", 1),
        ("START COPY", 2),
    ]
    assert {config.error for config in inputs.qr_configs[2:-2]} == {"L"}
    # No web page was asked for.
    assert set(tmp_path.iterdir()) == {tmp_path / "kit.pdf"}
    printed_text = " ".join(page.extract_text() for page in PdfReader(tmp_path / "kit.pdf").pages)
    for words in ("START 01", "PART 03", f"SPARE {len(codes) - 2:02d}", "START COPY 02"):
        assert words in printed_text


@pytest.mark.parametrize(("level", "size"), (("L", 2520), ("M", 2520), ("Q", 1994), ("H", 1852)))
def test_the_automatic_size_depends_on_the_correction(
    tmp_path: Path, level: str, size: int
) -> None:
    class Stop(Exception):
        pass

    def remember(_bundle, chunk_size, config):
        raise Stop(chunk_size, config.error)

    with pytest.raises(Stop) as stopped:
        render_kit_qr_document(
            output_path=tmp_path / "kit.pdf",
            config=replace(_CONFIG, qr_config=QrConfig(error=level)),
            variant="lean",
            chunk_size=None,
            payload_builder=remember,
        )
    assert stopped.value.args == (size, "L" if level == "M" else level)


def test_cancelled_kit_preserves_existing_output_and_removes_staging(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"original")
    control = ExecutionControl()

    class CancelAtRender:
        def emit(self, event_type, **payload):
            if event_type == "phase" and payload.get("id") == "render":
                control.request_cancel()

    with execution_session(control), events.event_session(CancelAtRender()):
        with pytest.raises(OperationCancelled):
            _create_kit(destination)
    assert destination.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {destination}


class HeardPages:
    """Keeps the phases and the pages of a run, in the order they are told."""

    def __init__(self) -> None:
        self.told: list[tuple[object, ...]] = []

    def emit(self, event_type, **payload):
        if event_type == "phase":
            self.told.append((payload["id"],))
        elif event_type == "progress":
            assert payload["details"] == {"document_type": "kit"}
            self.told.append((payload["unit"], payload["current"], payload["total"]))

    def checked(self) -> list[tuple[object, ...]]:
        return [report for report in self.told if report[0] == "checked pages"]


def test_every_page_of_a_kit_is_told_when_drawn_and_again_when_checked(tmp_path: Path) -> None:
    destination, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    heard = HeardPages()

    with events.event_session(heard):
        result = _create_kit(destination, html_path=html)

    pages = len(PdfReader(destination).pages)
    assert pages > 1
    assert heard.told[heard.told.index(("render",)) :] == [
        ("render",),
        *(("pages", page, pages) for page in range(pages + 1)),
        ("verify",),
        *(("checked pages", page, pages) for page in range(1, pages + 1)),
        ("save",),
    ]
    assert result.html_path == html
    assert html.read_bytes() == b"test bundle"
    assert set(tmp_path.iterdir()) == {destination, html}


def test_a_kit_with_unreadable_codes_keeps_the_older_one_and_tells_no_checked_page(
    tmp_path: Path, older_kit: tuple[Path, Path]
) -> None:
    destination, html = older_kit
    heard = HeardPages()

    with events.event_session(heard), pytest.raises(RenderValidationError, match="no usable QR"):
        _create_kit(destination, config=_UNREADABLE, html_path=html)

    assert ("verify",) in heard.told
    assert heard.checked() == []
    assert destination.read_bytes() == b"older PDF"
    assert html.read_bytes() == b"older web page"
    assert set(tmp_path.iterdir()) == {destination, html}


def test_a_kit_with_unreadable_codes_leaves_an_empty_folder_empty(tmp_path: Path) -> None:
    with pytest.raises(RenderValidationError, match="no usable QR"):
        _create_kit(tmp_path / "kit.pdf", config=_UNREADABLE, html_path=tmp_path / "kit.html")

    assert list(tmp_path.iterdir()) == []


def test_a_stop_while_a_kit_is_checked_keeps_the_old_one(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"original")
    control = ExecutionControl()

    class StopAtFirstCheckedPage(HeardPages):
        def emit(self, event_type, **payload):
            super().emit(event_type, **payload)
            if self.checked():
                control.request_cancel()

    heard = StopAtFirstCheckedPage()
    with execution_session(control), events.event_session(heard):
        with pytest.raises(OperationCancelled):
            _create_kit(destination)

    assert len(heard.checked()) == 1
    assert ("save",) not in heard.told
    assert destination.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {destination}
