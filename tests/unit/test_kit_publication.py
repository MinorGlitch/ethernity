"""Standalone kit publication preserves the destination until validation succeeds."""

from dataclasses import replace
from pathlib import Path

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
from ethernity.workflows.kit.service import render_kit_qr_document
from ethernity.workflows.shared import events

_CONFIG = AppConfig(
    design_name="sentinel", paper_size="A4", qr_config=QrConfig(), qr_chunk_size=1024
)


def _create_kit(
    path: Path, *, config: AppConfig | None = None, renderer=None, html_path: Path | None = None
):
    return render_kit_qr_document(
        output_path=path,
        config=config or _CONFIG,
        variant="lean",
        chunk_size=1200,
        bundle_loader=lambda **_kwargs: b"test bundle",
        payload_builder=lambda *_args: [b"shell", b"chunk-one", b"chunk-two"],
        render_pdf=renderer,
        html_path=html_path,
    )


@pytest.mark.parametrize("existing", (False, True))
@pytest.mark.parametrize("failure", ("paint", "validation"))
def test_failed_kit_preserves_destination_and_cleans_staging(
    tmp_path: Path, existing: bool, failure: str
) -> None:
    destination = tmp_path / "kit.pdf"
    if existing:
        _create_kit(destination)
    original = destination.read_bytes() if existing else None

    def fail_after_write(inputs):
        Path(inputs.output_path).write_bytes(b"partial PDF")
        raise OSError("paint failed")

    if failure == "paint":
        with pytest.raises(OSError, match="paint failed"):
            _create_kit(destination, renderer=fail_after_write)
    else:
        config = replace(_CONFIG, qr_config=QrConfig(dark="#fefefe", light="white"))
        with pytest.raises(RenderValidationError, match="no usable QR"):
            _create_kit(destination, config=config)

    assert (destination.read_bytes() if destination.exists() else None) == original
    assert set(tmp_path.iterdir()) == ({destination} if existing else set())


def test_validated_kit_replaces_existing_output(tmp_path: Path) -> None:
    destination = tmp_path / "kit.pdf"
    destination.write_bytes(b"previous contents")
    result = _create_kit(destination)
    assert result.output_path == destination
    assert result.chunk_count == 3
    assert len(PdfReader(destination).pages) > 0
    assert set(tmp_path.iterdir()) == {destination}


@pytest.mark.parametrize("level", ("Q", "H"))
def test_high_correction_is_lowered_only_for_the_startup_codes(tmp_path: Path, level: str) -> None:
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
        bundle_loader=lambda **_kwargs: b'<script>const p="' + b"A" * 4000 + b'";</script>',
        render_pdf=render,
    )
    assert result.chunk_count == len(printed_with) > 3
    assert printed_with[:2] == ["Q", "M"]
    assert set(printed_with[2:]) == {level}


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


@pytest.mark.parametrize("existing", (False, True))
def test_the_kit_is_also_saved_as_a_web_page(tmp_path: Path, existing: bool) -> None:
    destination, html = tmp_path / "kit.pdf", tmp_path / "kit.html"
    if existing:
        html.write_bytes(b"older kit")
    result = _create_kit(destination, html_path=html)
    assert result.html_path == html
    assert html.read_bytes() == b"test bundle"
    assert set(tmp_path.iterdir()) == {destination, html}


@pytest.mark.parametrize("existing", (False, True))
def test_a_kit_that_fails_its_check_saves_no_web_page(tmp_path: Path, existing: bool) -> None:
    html = tmp_path / "kit.html"
    if existing:
        html.write_bytes(b"older kit")
    unreadable = replace(_CONFIG, qr_config=QrConfig(dark="#fefefe", light="white"))
    with pytest.raises(RenderValidationError, match="no usable QR"):
        _create_kit(tmp_path / "kit.pdf", config=unreadable, html_path=html)
    assert set(tmp_path.iterdir()) == ({html} if existing else set())
    if existing:
        assert html.read_bytes() == b"older kit"
