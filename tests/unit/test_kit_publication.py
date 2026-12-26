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
    # Three codes, and the two startup codes once more.
    assert result.chunk_count == 5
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
    assert result.chunk_count == len(printed_with) > 6
    assert printed_with[:2] == printed_with[-2:] == ["M", "M"]
    assert set(printed_with[2:-2]) == {level}


def test_a_kit_prints_spares_and_both_startup_codes_twice(tmp_path: Path) -> None:
    seen = []

    def render(inputs):
        seen.append(inputs)
        return render_frames_to_pdf(inputs)

    render_kit_qr_document(
        output_path=tmp_path / "kit.pdf",
        config=_CONFIG,
        variant="lean",
        chunk_size=1200,
        bundle_loader=lambda **_kwargs: b'<script>const p="' + b"A" * 4000 + b'";</script>',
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
            bundle_loader=lambda **_kwargs: b"test bundle",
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
    heard = HeardPages()

    with events.event_session(heard):
        _create_kit(tmp_path / "kit.pdf")

    pages = len(PdfReader(tmp_path / "kit.pdf").pages)
    assert pages > 1
    assert heard.told[heard.told.index(("render",)) :] == [
        ("render",),
        *(("pages", page, pages) for page in range(pages + 1)),
        ("verify",),
        *(("checked pages", page, pages) for page in range(1, pages + 1)),
        ("save",),
    ]


def test_a_page_of_a_kit_with_unreadable_codes_is_not_told_as_checked(tmp_path: Path) -> None:
    heard = HeardPages()
    config = replace(_CONFIG, qr_config=QrConfig(dark="#fefefe", light="white"))

    with events.event_session(heard), pytest.raises(RenderValidationError, match="no usable QR"):
        _create_kit(tmp_path / "kit.pdf", config=config)

    assert ("verify",) in heard.told
    assert heard.checked() == []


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
